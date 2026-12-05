# Reporting a security problem

Report it in private first. Do not open a public issue or pull request for it.

Write to khimanialiasgar@gmail.com. Say what you found, how to reproduce it, and what you think it allows. A maintainer will reply to confirm the report arrived.

Atelier is under construction and has no released version. Fixes go to `main`.

## Known and already stated

These are in the README, so they need no report:

- The API has no login of its own.
- The API passes its Anthropic key into the sandbox it starts. The model gateway that removes this is not built yet.
- A GPU job runs in Docker on the GPU box, which amounts to root on that machine.
