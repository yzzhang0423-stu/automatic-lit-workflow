---
name: lit-status
description: Show lit-workflow project status - list projects, or one project's step, stage, decisions waiting for the user, fallbacks in use and spend. Use when the user runs /lit-workflow:lit-status or asks where a literature project stands.
argument-hint: "[project name]"
---

# lit-status

Run (write the path literally):

```bash
"${CLAUDE_PLUGIN_ROOT}/bin/litwf" status $ARGUMENTS
```

- No argument: lists projects under the projects root (`$LITWF_PROJECTS`, default `~/lit-workflow-projects/`).
- With a project name: shows step, stage, items waiting for the user, recent decisions, fallbacks and spend.

Show the output, then say in one sentence what the next action is: what the user must decide, or which stage runs next. If the project is in step 1, the next action comes from the stage table in the lit-scoping skill.
