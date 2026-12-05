# Security and responsible disclosure

## Deployment boundary

syrBioGPT is a single-machine research workbench for trusted users, not a public
multi-tenant service. The backend can control Docker. Do not expose it directly
to the internet without authentication, TLS, and network access controls.

Keep `.env`, `instance/`, model login state, database credentials, project data,
and Specialist environment images private. Store your own provider keys locally;
this source release includes no usable provider credentials. Never commit keys,
upload a whole runtime directory, or publish unredacted logs or `docker compose
config` output. If a credential is exposed, revoke or rotate it first: removing
the file or rewriting Git history cannot recall copies already obtained.

## Reporting a vulnerability

Use GitHub's private vulnerability reporting in the repository Security tab when
available. Do not put exploit details, tokens, patient information, or private
project files in a public issue. If private reporting is unavailable, request a
private contact channel from the maintainers without including sensitive details.

## Scope of release checks

Pre-publication credential scanning reduces accidental disclosure risk. It is
not a complete application security audit and cannot guarantee that every secret
or vulnerability has been detected. Review changes and dependencies before
deployment, and independently verify any scientific conclusions.
