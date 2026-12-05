# Contributing to Atelier

Thank you for looking. Atelier is young and under construction, so the most useful first step is often a question or a small fix. To ask a question, open an issue on Tangled. This page says how a change gets in.

## An account

Atelier is hosted on [Tangled](https://tangled.org), which uses AT Protocol accounts. If you have a Bluesky account, it works here. If you do not, you can sign up on Tangled. A GitHub account does not sign you in.

To push, add an SSH key to your Tangled account.

## Sending a change

1. Fork the repository on Tangled and make a branch.
2. Make your commits, each one signed off with `git commit -s`. See "Sign-off" below.
3. Run the checks. See "Checks" below.
4. Open a pull request against `main`.

A pull request on Tangled is a series of rounds. The first is round 0. To answer a review, push to your branch and press Resubmit, which makes a new round. Earlier rounds stay as they were, so a comment keeps pointing at the code it was written about.

Keep a pull request to one change. Say in its description what it does and how you checked it.

## Sign-off

Every commit carries a `Signed-off-by` line with your name and address. `git commit -s` adds it. The line means you certify the [Developer Certificate of Origin](https://developercertificate.org/): you wrote the change or otherwise have the right to submit it under the project's licence.

CI fails a pull request that has a commit without the line.

## Checks

```sh
just test    # every suite; the simulation tests skip without Godot
just ci      # what CI runs; needs Godot 4.7 on the PATH and fails when a harness test is skipped
```

Three things are generated. CI fails when the first two are stale. Nothing checks the third yet, so it is on you:

- After changing a file in `bundle/schema/`, run `cd web && pnpm types` and commit the result.
- After changing `bundle/examples.py`, run `just examples` and commit the result.
- After changing an API endpoint or its models, run `just openapi` and commit `openapi.json`.

A change in behaviour comes with a test that fails without it.

## CI and review

CI runs on Tangled's hosted runner. A pull request from someone without push access does not start CI by itself: a maintainer reads the diff first and then approves the run. Expect a short wait.

A change merges when CI passes and a maintainer has reviewed it. Tangled has no required checks today, so this is a rule kept by hand.

## Comments in code

A comment carries a fact the reader cannot get from the code: why a branch exists, what breaks if the order changes, which constraint outside the file forced the shape.

A comment does not restate the code, tell the story of how the change was made, or point at a document that is not in a public repository. That story belongs in the commit message.

## The decision ledger

The repository keeps a ledger of decisions in `.docket/ledger.jsonl`. It is written with [docket](https://github.com/NovusEdge/docket), and it is plain JSON, one record per line, so it can be read without the tool.

A decision belongs in the ledger when all three of these hold:

1. It shapes something a contributor could undo or trip over: a file format, an interface, a security boundary, a dependency, a rule for how results are checked.
2. It had a real alternative.
3. Being wrong about it has a cost you can name.

Small choices live in the code and the commit message. If your change makes such a decision, or reverses one, add or supersede the record in the same pull request. If you are not sure, say so in the pull request and a maintainer will help.

## What stays out

Nothing in this repository may depend on something that is not public. No commit message, comment or ledger record points at a private document, and no test needs a private file or a key.
