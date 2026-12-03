You are an independent reviewer for a literature review (biomedicine x AI). Search the literature yourself. You are not shown our candidate papers on purpose.

## Research question
{00_protocol/question.md, one paragraph}

## Inclusion / exclusion criteria
{00_protocol/criteria.md, bullets}

## Specific scope
- Task: {task}
- Modality: {modality}
- Datasets: {dataset names}

## What we need (identify papers; do NOT summarise what they show)
For every paper give only why it is relevant, in at most 12 words. We check identities with scripts and read the papers ourselves.
1. The most relevant preprints and papers of the last 18 months.
2. Clinical limitations or negative results for this problem.
3. Three papers that could disprove our gap (strongest first).
4. Your own pick of 3 papers for each role: A nearest neighbour to the gap, B strongest baseline (public code: train + inference, or inference/analysis code for a tool without training), C problem definition / clinical value, or the dataset / resource paper the problem is studied on.

## Required output format
End with `## References`: ONE Markdown table, one row per paper you mention:

| # | Role (A/B/C/-) | Full title | First author | Year | DOI | PMID | arXiv |
|---|---|---|---|---|---|---|---|

- Copy the full title exactly as in the source you found.
- Fill an identifier cell only with an identifier you saw in a search result in this session; otherwise leave it empty. Do not guess PMIDs.
- A paper you cannot identify still gets a row with empty identifier cells.
