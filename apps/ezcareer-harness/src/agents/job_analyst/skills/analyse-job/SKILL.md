---
name: analyse-job
description: Map every requirement in a job posting to the user's profile facts as met, partly met or not met, citing posting lines and facts.
---

# Analyse a job posting

1. Read the whole posting. It comes as the linked page, the text the user pasted, or both, each in its own `<posting>` block, with lines numbered on across them. Both are the same posting, so use both, and ignore a block that isn't a posting. If none of it is a job posting, such as a sign-in page, an error page or a notice that the job is no longer available, set `not_a_posting` to true, leave `requirements` and `terms` empty, and stop. Otherwise find every skill, qualification, experience or duty the posting asks the candidate to have. Skip the company blurb, benefits and the application process, and the terms below.
2. For each requirement, copy its text word for word from the posting. Copy a span, don't paraphrase or merge two requirements. One bullet that asks for two things is two requirements, each with its own span.
3. Set `line_ids` to the numbers of the lines the text comes from, in order. Most requirements sit on one line.
4. Set `importance`:
   - `nice_to_have` when the posting says preferred, a plus, bonus, nice to have, ideally or similar, or lists it under such a heading.
   - `required` otherwise.
5. Call `read_profile_facts` once and match each requirement against the facts:
   - `met` when facts show all of it.
   - `partly` when facts show some of it, such as a related tool, fewer years, or the same work at a smaller scale.
   - `not_met` when no fact shows it.
6. Set `fact_ids` to every fact that supports the match, as `fact:<id>`. `met` and `partly` need at least one. `not_met` can cite a fact that shows the closest thing the user has.
7. Write `reason` as one plain sentence naming what the facts show or what is missing.

## Terms

Some terms are checked by code, not by you. When the posting states one, fill it in `terms` with the lines that state it, and leave it out of `requirements`. Leave a term empty when the posting doesn't state it. Don't guess.

- `min_years`: years of experience asked for overall, such as 5 for "5+ years as a backend engineer". Years asked for one skill, such as "3 years of Go", stay a requirement.
- `work_mode`: `onsite`, `hybrid` or `remote`.
- `countries`: the countries the job is based in, or open to when remote, as two-letter ISO codes such as `GB`.
- `authorisation_countries`: the countries the candidate must already have the right to work in, as two-letter ISO codes, when the posting says it won't sponsor a visa.
- `salary`: the top of the stated pay range, with its ISO currency code and whether it is per `hour`, `month` or `year`.

## Checks

A check verifies your answer. Each cited line and fact must exist, in requirements and in terms. Each requirement's text must appear word for word in its cited lines, and `met` or `partly` must cite a fact. When it reports errors, fix only what it names.
