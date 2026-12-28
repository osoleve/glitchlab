# Security policy

## Reporting a vulnerability

Please do not open a public issue for a suspected vulnerability. Use **Report a
vulnerability** in this repository's **Security** tab to share details privately.
If that option is unavailable, contact the maintainer through their GitHub profile
before sending sensitive information.

Include the affected commit or version, reproduction steps, expected impact, and
any suggested mitigation. You should receive an acknowledgement within seven days.

## Security boundaries

Glitchlab is local-first research software, not a hardened multi-user service.
By default it binds to loopback and restricts file nodes to `GLITCHLAB_WORKSPACE`.
Do not expose Glitchlab directly to an untrusted network. It does not provide
authentication or tenant isolation.

Provider credentials must be supplied through environment variables. A graph names
the variable, and the server sends its value only to destinations that are built in or
listed in `GLITCHLAB_KEY_DESTINATIONS`. File nodes do not open `.env` files, and they do
not write to hidden files, saved graphs and workflows, the completion cache, or
Glitchlab's own folder outside `runs/`. A graph can still read other workspace files,
overwrite ordinary ones, use your keys at their allowed destinations, and send data to
any address it names, so run a graph you did not write only in a workspace that holds
nothing private. Saved graphs
may contain prompts, model outputs, source paths, endpoint URLs, and experiment
provenance, so review those artifacts before sharing them.

Only the latest commit on `main` receives security fixes while the project is in alpha.
