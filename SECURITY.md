# Security policy

distill holds an organization's knowledge and decides who may read it, so security reports
are taken seriously.

## Reporting a vulnerability

**Please don't open a public issue.** Report it privately through GitHub:
[Report a vulnerability](https://github.com/Santhosraj/distill/security/advisories/new)
(the repository's *Security* tab, *Report a vulnerability*).

Include what you can of:

- what an attacker can do, and what they need first (an account, a source they can write
  to, network access to the factory ...);
- steps or a proof of concept to reproduce it;
- the version or commit, and the relevant `distill.yaml` settings (with secrets removed).

You'll get an acknowledgement as soon as possible, normally within a week, then updates while
it is fixed. Once a fix is released, the advisory is published with credit to you, unless
you prefer not to be named.

## Supported versions

distill is in early development (0.x). Fixes go into the latest release only, so please
upgrade before reporting.

## What counts

Especially welcome:

- **Permission leaks**: someone reading knowledge that came from a source their groups may
  not read, through search, answers, briefs, the graph, sessions, exports or any other
  route.
- **Sign-in and tokens**: bypassing the domain, tenant or group rules; token or session
  theft; CSRF on the web app; open redirects in the sign-in flow.
- **Reviewer rights**: changing knowledge, approving changes or running the factory without
  reviewer or owner rights.
- **Prompt injection that crosses a boundary**: source text or an agent's report that makes
  the curator leak restricted knowledge or get past the review gate.
- **Secrets**: credentials read from source folders, or surviving the scrubber into units,
  logs or answers.
- **distill-agent and the installers**: anything that runs code or writes files it shouldn't
  on a person's machine.

Not in scope: what a model you configured says (beyond the boundaries above), attacks that
need control of the machine running the factory, and denial of service by an
already-authorized user.

## Running distill safely

- Put HTTPS in front of any factory that isn't only on `127.0.0.1`, and set
  `auto.public_url` to the HTTPS address.
- Keep OAuth client secrets and model API keys in environment variables, never in
  `distill.yaml` or the repository.
- Allow sign-in only from your domains (`allow_domains`) or named accounts, and keep
  `owners` and reviewer groups small.
- Give each source the narrowest `acl` that fits.
- Revoke keys you no longer use (`distill keys`), and prefer sign-in over keys for people.
