# Where the code came from

`api/`, `harness/`, `infra/`, `tools/`, `openapi.json` and the `justfile` were copied on 4 December 2026 from postharmonic at commit `2673540` (github.com/ns27-aaa1v/postharmonic). postharmonic was built on 3 December 2026 at the NS27 Arctic Express hackathon by Aliasgar Khimani's team.

postharmonic carried no licence file. The team agreed to this reuse, and Ashutosh and blackkop agreed in writing to their work being published under the Apache License 2.0.

In the commit that added the copy, postharmonic was renamed to atelier throughout the code. Two other things changed in that commit: the DBOS application version in `api/app/main.py` and the `test` recipe in the `justfile`. Since then the payments, the model marketplace and the paper watch that postharmonic had were removed, and example runs written for the purpose became the test fixtures.

`web/` was built in December 2026. Its look, meaning the colours, type and component rules in `web/src/index.css`, comes from askfolo's site at Aliasgar Khimani's direction. `bundle/`, `ci/` and `fixtures/` were written new in December 2026.

This repository starts from one commit: the tree as it stood when the project was opened. The earlier history is not in it.

## Thanks

To Ashutosh and blackkop, who built postharmonic with Aliasgar Khimani at the hackathon.
