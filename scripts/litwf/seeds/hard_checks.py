"""Step 2 S6: hard conditions, checked by opening the links (never assumed).

    litwf hard-checks <project> [--ids <node ids>]   (default: every paper in extract.jsonl)
    litwf hard-checks <project> --reverdict          recompute code verdicts from the saved records (no network)

Per paper:
- code: candidate repositories supplied by the coordinator (`--repo NODE=owner/name`, e.g. an official repo the
  paper text does not link), the extracted `code_link`, GitHub URLs in the abstract / open full text,
  the Hugging Face paper page (`githubRepo`) and a GitHub search for the arXiv id / DOI, then the exact title, in READMEs. Each repo is
  opened: exists, not archived/empty, has a training script, has an inference/eval script, README names the paper
  (title words, arXiv id or DOI), README mentions weights and data.
- data: extracted `data_link` and dataset URLs in the full text (Zenodo, Figshare, PhysioNet, Synapse, Kaggle,
  grand-challenge, HF datasets, TCIA, OSF, Mendeley, Dryad) are opened: reachable / restricted / broken.
Writes 02_seeds/hard_checks.json and hard_checks.md. The coordinator fills the compute column against resources.md.
"""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path

from ..common import fetch, ledger, state
from .graphdb import Graph, norm_title
from .reading import _read_jsonl, _safe

GH_URL = re.compile(r"github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", re.I)
DATA_URL = re.compile(r"https?://[^\s)\]>\"']*(zenodo\.org|figshare\.com|physionet\.org|synapse\.org|kaggle\.com|"
                      r"grand-challenge\.org|huggingface\.co/datasets|cancerimagingarchive\.net|osf\.io|"
                      r"data\.mendeley\.com|datadryad\.org|openneuro\.org)[^\s)\]>\"']*", re.I)
# a file named *trainer* is training code too: nnU-Net plugins ship only e.g. nnUNetTrainerSkeletonRecall.py
TRAIN = re.compile(r"(^|/)((train|training|run_train|main_train|finetune|fine_tune)[^/]*|[^/]*trainer[^/]*)\.(py|sh|ipynb)$",
                   re.I)
INFER = re.compile(r"(^|/)(infer|inference|predict|prediction|test|eval|evaluate|demo|run_inference)[^/]*\.(py|sh|ipynb)$",
                   re.I)
# entry points of analysis tools that have no training stage (graph extractors, quantification toolboxes, GUIs)
ANALYSIS = re.compile(r"(^|/)(analy[sz]\w*|quantif\w*|pipeline|process\w*|run|main|app|cli|gui|extract\w*)[^/]*"
                      r"\.(py|m|sh|ipynb|r|jl)$", re.I)
SKIP_OWNERS = {"orgs", "topics", "features", "sponsors", "about", "login", "marketplace"}


def repo_candidates(text: str) -> list[str]:
    out = []
    for o, r in GH_URL.findall(text or ""):
        r = re.sub(r"\.git$", "", r.rstrip("."))
        if o.lower() in SKIP_OWNERS:
            continue
        full = f"{o}/{r}"
        if full.lower() not in [x.lower() for x in out]:
            out.append(full)
    return out


# DOIs of data repositories, bare or inside a doi.org link (Europe PMC text keeps only "10.5281/zenodo.N")
DATA_DOI = re.compile(r"\b10\.(?:5281/zenodo\.\d+|6084/m9\.figshare\.[\d.]+(?:\.v\d+)?|5061/dryad\.[a-z0-9]+|"
                      r"17632/[a-z0-9]+(?:\.\d+)?|13026/[a-z0-9.-]+|7303/syn\d+)", re.I)


def data_links(text: str) -> list[str]:
    out = []
    for m in DATA_URL.finditer(text or ""):
        u = m.group(0).rstrip(".,;")
        if u not in out and re.sub(r"^https?://[^/]+", "", u).strip("/"):  # a repository home page is not a data link
            out.append(u)
    for m in DATA_DOI.finditer(text or ""):
        u = "https://doi.org/" + m.group(0).rstrip(".,;")
        if u not in out and not any(m.group(0).split("/", 1)[1] in x for x in out):
            out.append(u)
    return out


def readme_matches(readme: str, title: str | None, arxiv: str | None, doi: str | None) -> bool:
    low = (readme or "").lower()
    if arxiv and arxiv.lower() in low:
        return True
    if doi and doi.lower() in low:
        return True
    words = [w for w in norm_title(title).split() if len(w) > 3]
    if not words:
        return False
    nr = norm_title(readme)
    return sum(w in nr for w in words) / len(words) >= 0.6


def tree_flags(paths: list[str]) -> dict:
    return {"has_train": any(TRAIN.search(p) for p in paths), "has_infer": any(INFER.search(p) for p in paths),
            "has_analysis": any(ANALYSIS.search(p) for p in paths), "n_files": len(paths)}


def check_repo(full: str, row) -> dict:
    out = {"repo": f"https://github.com/{full}"}
    try:
        info = fetch.get_json("github", f"/repos/{full}", ttl=86400)
    except fetch.SourceUnavailable as ex:
        out.update(status="unreachable", note=str(ex)[:80])
        return out
    out.update(status="reachable", archived=info.get("archived"), stars=info.get("stargazers_count"),
               pushed=(info.get("pushed_at") or "")[:10], license=(info.get("license") or {}).get("spdx_id"))
    branch = info.get("default_branch") or "main"
    try:
        tree = fetch.get_json("github", f"/repos/{full}/git/trees/{branch}", {"recursive": 1}, ttl=86400)
        out.update(tree_flags([t["path"] for t in tree.get("tree", []) if t.get("type") == "blob"]))
    except fetch.SourceUnavailable:
        out.update(has_train=None, has_infer=None, n_files=None)
    try:
        rd = fetch.get_json("github", f"/repos/{full}/readme", ttl=86400)
        readme = base64.b64decode(rd.get("content", "")).decode("utf-8", "replace")
    except (fetch.SourceUnavailable, ValueError):
        readme = ""
    low = readme.lower()
    out.update(readme_names_paper=readme_matches(readme, row["title"], row["arxiv"], row["doi"]),
               readme_head_names_paper=readme_matches(readme[:800], row["title"], row["arxiv"], row["doi"]),
               readme_mentions_weights=bool(re.search(r"checkpoint|weights|pretrained|model zoo|huggingface\.co/", low)),
               readme_mentions_data=bool(re.search(r"dataset|data preparation|download the data|data/", low)))
    return out


def check_link(url: str) -> dict:
    try:
        st, _, _ = fetch.call("web", "", base=url, ok_status=(401, 403, 404, 410), retries=1)
    except fetch.SourceUnavailable as ex:
        return {"url": url, "status": "unreachable", "note": str(ex)[:60]}
    return {"url": url, "http": st, "status": {200: "reachable", 401: "restricted", 403: "restricted"}.get(st, "broken")}


def gh_search(q: str) -> list[str]:
    try:
        d = fetch.get_json("github_search", "/search/repositories", {"q": q, "per_page": 5}, ttl=86400)
    except fetch.SourceUnavailable:
        return []
    return [x["full_name"] for x in d.get("items", [])]


def hf_repo(arxiv: str | None) -> str | None:
    if not arxiv:
        return None
    try:
        d = fetch.get_json("hf_daily", f"/papers/{arxiv}", ttl=7 * 86400)
    except fetch.SourceUnavailable:
        return None
    m = GH_URL.search(d.get("githubRepo") or "")
    return f"{m.group(1)}/{m.group(2)}" if m else None


def _add(repos: list[str], found_via: dict, r: str, how: str) -> None:
    if r.lower() not in [x.lower() for x in repos]:
        repos.append(r)
        found_via[r] = how


def title_query(title: str | None) -> str | None:
    """GitHub search phrase for an exact title (quotes and punctuation that break the query removed)."""
    t = re.sub(r"[\"'`:;,()\[\]{}?!]", " ", title or "")
    t = re.sub(r"\s+", " ", t).strip()
    return f'"{t}" in:readme' if len(t) >= 12 else None


def gather_repos(row, text: str, coordinator: list[str]) -> tuple[list[str], dict]:
    """Candidate repos, in check order: coordinator-supplied, paper text, Hugging Face page, then GitHub search by
    arXiv id / DOI, then by exact title (searches only when nothing else was found)."""
    repos, found_via = [], {}
    for r in coordinator:
        _add(repos, found_via, r, "coordinator")
    for r in repo_candidates(text):
        _add(repos, found_via, r, "paper text")
    h = hf_repo(row["arxiv"])
    if h:
        _add(repos, found_via, h, "huggingface paper page")
    if not repos:
        for q in ([f'"{row["arxiv"]}" in:readme'] if row["arxiv"] else []) + ([f'"{row["doi"]}" in:readme'] if row["doi"] else []):
            for r in gh_search(q):
                _add(repos, found_via, r, "github search")
    if not repos and title_query(row["title"]):
        for r in gh_search(title_query(row["title"])):
            _add(repos, found_via, r, "github search")
    return repos, found_via


def parse_repo_args(items: list[str] | None) -> dict[str, list[str]]:
    """--repo NODE=owner/name (or a github URL) -> {node: [owner/name, ...]}."""
    out: dict[str, list[str]] = {}
    for it in items or []:
        if "=" not in it:
            raise SystemExit(f"--repo needs NODE=owner/name, got {it!r}")
        k, v = it.split("=", 1)
        m = GH_URL.search(v) or re.fullmatch(r"\s*([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)\s*", v)
        if not m:
            raise SystemExit(f"--repo: not a GitHub repo: {v!r}")
        out.setdefault(k.strip(), []).append(f"{m.group(1)}/{re.sub(r'[.]git$', '', m.group(2))}")
    return out


def verdict(rec: dict) -> str:
    # a repo found by search must name the paper at the top of its README (repos that merely cite it do not count)
    good = [r for r in rec["repos"] if r.get("status") == "reachable" and r.get("readme_names_paper")
            and (r.get("found_via") != "github search" or r.get("readme_head_names_paper"))]
    if not good:
        return "no verified code"
    r = max(good, key=lambda x: (bool(x.get("has_train")) and bool(x.get("has_infer")),
                                 bool(x.get("has_infer") or x.get("has_analysis")), bool(x.get("has_train")),
                                 x.get("stars") or 0))
    if r.get("has_train") and r.get("has_infer"):
        return "code: train + inference"
    if not r.get("has_train") and (r.get("has_infer") or r.get("has_analysis")):
        return "code: inference/analysis"  # runs end to end without a training stage (analysis tool, pretrained model)
    if r.get("has_train"):
        return "code: partial"  # training code without an inference entry point
    return "code: repo only"


B_CODE_OK = ("code: train + inference", "code: inference/analysis")


def run(root: Path, nids: list[str], extra: dict[str, list[str]] | None = None) -> list[dict]:
    g = Graph(root / "02_seeds" / "cache" / "graph.db")
    ext = {r["id"]: r for r in _read_jsonl(root / "02_seeds" / "extract.jsonl")} \
        if (root / "02_seeds" / "extract.jsonl").exists() else {}
    out = []
    for k in nids:
        row = g.node(k)
        if row is None:
            continue
        ft_p = root / "02_seeds" / "fulltext" / f"{_safe(k)}.txt"
        text = (row["abstract"] or "") + "\n" + (ft_p.read_text(encoding="utf-8") if ft_p.exists() else "")
        f = (ext.get(k) or {}).get("fields", {})
        text += "\n" + (f.get("code_link") or {}).get("value", "") + "\n" + (f.get("data_link") or {}).get("value", "")
        repos, found_via = gather_repos(row, text, (extra or {}).get(k, []))
        checked = []
        for r in repos[:4]:
            c = check_repo(r, row)
            c["found_via"] = found_via.get(r, "")
            checked.append(c)
        links = [check_link(u) for u in data_links(text)[:5]]
        rec = {"id": k, "identifier": g.ident(row), "title": row["title"], "fulltext_read": ft_p.exists(),
               "note": "repos found by GitHub search count only if the README names the paper at the top; "
                       "coordinator-supplied repos are verified like repos linked in the paper",
               "repos": checked, "data_links": links}
        rec["code_verdict"] = verdict(rec)
        rec["data_verdict"] = ("data link reachable" if any(x["status"] == "reachable" for x in links) else
                               "data restricted" if any(x["status"] == "restricted" for x in links) else
                               "no data link found" if not links else "data link broken")
        out.append(rec)
    g.close()
    return out


def write_md(root: Path, recs: list[dict]) -> None:
    lines = ["# Hard checks (step 2 S6)", "",
             "Every link below was opened by `litwf hard-checks`. 'README names paper' = the README contains the arXiv id, "
             "the DOI or most title words. Fill the Compute column against 00_protocol/resources.md (yes / no / ?).", "",
             "| # | Paper | Code verdict | Repo (train/infer/README names paper) | Data verdict | Full text read | Compute |",
             "|---|---|---|---|---|---|---|"]
    for i, r in enumerate(recs, 1):
        rp = "; ".join(f"{x['repo'].split('github.com/')[1]} ({'T' if x.get('has_train') else '-'}/"
                       f"{'I' if x.get('has_infer') else '-'}/{'yes' if x.get('readme_names_paper') else 'no'})"
                       for x in r["repos"] if x.get("status") == "reachable") or "none"
        lines.append(f"| {i} | {r['title'][:90]} ({r['identifier']}) | {r['code_verdict']} | {rp} | {r['data_verdict']} | "
                     f"{'yes' if r['fulltext_read'] else 'no'} | ? |")
    p = root / "02_seeds" / "hard_checks.md"
    old = p.read_text(encoding="utf-8") if p.exists() else ""
    if "| ? |" not in old and old:
        lines.append("\n(Previous version replaced; re-enter the Compute column.)")
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")


def default_ids(root: Path) -> list[str]:
    """Extracted papers plus the anchors: anchors are seed candidates too, but they are not in the rank
    tables, so the extraction set never contains them (trial 2026-12-02: Skeleton Recall, VesselVio unchecked)."""
    d = root / "02_seeds"
    ids = [r["id"] for r in _read_jsonl(d / "extract.jsonl")] if (d / "extract.jsonl").exists() else []
    if (d / "anchors.json").exists():
        ids += [a["node"] for a in json.loads((d / "anchors.json").read_text(encoding="utf-8"))
                if a.get("node") and a["node"] not in ids]
    return ids


def reverdict(root: Path) -> dict[str, tuple[str, str]]:
    """Recompute the code verdicts of hard_checks.json from the saved repo records (no network); the verdict cells of
    hard_checks.md are updated in place so a filled Compute column is kept. Returns {id: (old, new)} for changes."""
    p = root / "02_seeds" / "hard_checks.json"
    recs = json.loads(p.read_text(encoding="utf-8"))
    changed = {}
    md_p = root / "02_seeds" / "hard_checks.md"
    md = md_p.read_text(encoding="utf-8") if md_p.exists() else ""
    for r in recs:
        new = verdict(r)
        if new != r.get("code_verdict"):
            changed[r["id"]] = (r.get("code_verdict"), new)
            md = "\n".join(ln.replace(f"| {r.get('code_verdict')} |", f"| {new} |", 1)
                           if f"({r['identifier']})" in ln else ln for ln in md.split("\n"))
            r["code_verdict"] = new
    p.write_text(json.dumps(recs, ensure_ascii=False, indent=1), encoding="utf-8")
    if md:
        md_p.write_text(md, encoding="utf-8")
    return changed


def main(args) -> int:
    root = state.project_dir(args.project)
    if getattr(args, "reverdict", False):
        ch = reverdict(root)
        ledger.log(root, "S6 hard checks re-graded (no network)", [f"{k}: {a} -> {b}" for k, (a, b) in ch.items()] or ["no change"])
        print(json.dumps({k: f"{a} -> {b}" for k, (a, b) in ch.items()}))
        return 0
    extra = parse_repo_args(getattr(args, "repo", None))
    nids = args.ids or default_ids(root)
    nids += [k for k in extra if k not in nids]
    recs = run(root, nids, extra)
    (root / "02_seeds" / "hard_checks.json").write_text(json.dumps(recs, ensure_ascii=False, indent=1), encoding="utf-8")
    write_md(root, recs)
    summ = {}
    for r in recs:
        summ[r["code_verdict"]] = summ.get(r["code_verdict"], 0) + 1
    ledger.log(root, "S6 hard checks", [f"{len(recs)} papers: {json.dumps(summ)}"])
    print(f"{len(recs)} papers checked: {json.dumps(summ)} -> 02_seeds/hard_checks.md")
    return 0
