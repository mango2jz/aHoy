# Spec open questions

Defaults picked in [SPEC.md](../SPEC.md) v6.1 that the user can override. Numbers are stable; later notes cite them.

None blocking. Defaults picked, which you can override:
1. **"Simpler" moves into the Learn… ring** so the first ring stays small. *(v6.1: with model moves now in the Explore… ring, the first ring no longer competes for space with them.)*
2. **Document sessions can't be shared.** Sharing them needs a new access rule (named GitHub users, or any signed-in user), since there is no repo to check. Later.
3. **`validated` needs two passes from different steps**, of any kind, with no failure since. One pass shows as `passed_once`. Loosen it only if it feels too strict in use; the research does not support one pass as proof.
4. **The model grades checks.** It is weaker than an exact-answer check, but most claims have no exact answer. The UI labels it, and it can be prompt-injected by the source (see "Checks").
5. **A submitted marker for intake.** `goal` alone cannot tell "skipped without a goal" from "not submitted", so `sessions.intake_submitted_at` is set once. It is a mutable column on `sessions` (like `status`), not on a node, so append-only nodes hold.
6. **robots.txt is not checked.** A Link fetch is one user-requested page, like a browser visit, not a crawl. Checking robots.txt would refuse some papers. Your call.
7. **PDF sections are pages**, not detected headings. Pages are deterministic and easy to cite; headings would read better but extraction of headings from PDFs is unreliable.
8. **Video** is out of the MVP (your choice). Gemini can read YouTube URLs directly, but then refs can't be verified against a local transcript; a transcript-based source kind would fit this design better. Later.
9. **The R§5 open questions still stand:** no study tests this intake in an LLM explanation tree, and how many checks a captain tolerates is unknown. The evals and Checkpoint use are the test.
10. **Challenge stays in**, although the research rates its basis (Key Assumptions Check, Feduzi) practitioner or theoretical, not strongly empirical. It is the only tool aimed at the unknown-knowns quadrant. Cut it if the MVP must shrink.
11. **The unread-territory view stays in** (`/coverage`), because without it the map has no unknown-unknowns quadrant. It is computed from the tool nodes on the path (paths read, sections read), with no new table. The critic suggested cutting it; your call.
12. **Hosting target:** a single **Linux VM** running Docker Engine with gVisor, Caddy, the backend and the runner, plus managed Postgres. Managed sandbox platforms (e.g. GKE Sandbox) don't expose a Docker socket and don't fit the runner design; nested Docker on PaaS hosts is unverified. The VM provider is still open.
13. **Auto mode stays in the MVP** (D16). The architect review suggested deferring it to cut risk; that is your call.
14. **Public repos without installing the App** are a non-goal. Adding them later means reading through the user's token and treating every signed-in user as having access.
15. **Pasted SHAs from forks:** still to verify against real GitHub (the T23 fork-commit spike, open in [tasks/github.md](../tasks/github.md)); see "Repo cache".
16. **Who writes the Explore… directions (D24)?** The waypoint's own model call, in the MVP. A separate fast, cheap "System 1" model reading the node's path was considered and deferred:
    - *Against it now:* the main call has already paid for the path and the source it just read, so directions cost only ~100 extra output tokens. A second call re-sends the path, adds a second failure mode, needs somewhere mutable to store results (nodes are append-only), and would either delay the waypoint or make the ring empty while it runs. A small model that never read the source suggests generic directions. A second vendor would also break D5.
    - *When to revisit:* (a) a "More directions…" re-roll on an existing node, which must be a separate call anyway; (b) local models (D6), where the main model is slow and a small model is the cheap one; (c) evals showing the main model's directions are narrow (all `tangent`, or repeating Deeper). Then add an `explore` model role (cheapest allowed Gemini tier, input = path titles, summaries, goal and claims; no tools), stored as a new append-only node kind, not by editing the waypoint.
17. **Model moves leave the first ring** (D10, revised). The alternative is keeping 1–2 top moves on the first ring as well as the full list in Explore…; that brings back the space fight Open Question 1 solved. Your call.
