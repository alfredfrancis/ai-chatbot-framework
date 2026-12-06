# Security policy

## Reporting a vulnerability

Please report security issues privately, not in public issues, pull requests or discussions.

Use GitHub's private vulnerability reporting: **Security → Report a vulnerability** on this repository
([direct link](https://github.com/alfredfrancis/ai-chatbot-framework/security/advisories/new)).

Include what you can of:

- the affected version or commit, and the configuration (sandbox kind, sign-up settings, deployment);
- the steps to reproduce, and what an attacker gains;
- whether you found it with automated or AI-assisted tools, and where its details have been shared.

You can expect an acknowledgement within 7 days and an assessment within 14. We fix confirmed issues in the next
release, publish a GitHub Security Advisory with it, and credit you unless you'd rather not be named. We ask
for up to 90 days before public disclosure, and less once a fixed release is out.

Please test only against your own installation. Don't access other people's data or disrupt a service that
isn't yours.

## Supported versions

Security fixes go into the latest release and `master`. Older releases don't get backports: upgrade to get a fix.

## What counts

AI Chatbot Framework treats every signed-in person, including members, as untrusted towards the server,
other people's data and the server's network. Examples of issues we want to hear about:

- reading or changing another person's chats, files, memory, connections, tokens or settings;
- getting out of the sandbox, or reaching the host, the Docker socket, other sandboxes or private networks
  from it;
- making the app's own process reach private or metadata addresses (for example through remote MCP servers,
  their OAuth sign-in or a model server address), unless the operator allowed them with
  `ACF_ALLOW_PRIVATE_HOSTS`;
- using the server's model key, budget or cloud credentials in ways the configuration doesn't allow;
- getting a higher role than you were given;
- prompt injection that saves itself into memory or skills past the built-in check (`acf/scan.py`).

Usually out of scope: anything that needs an owner's or admin's own access, a self-hosted instance set up
against the hardening guide ([deploy/README.md](deploy/README.md)), `ACF_SANDBOX=local` (development only, with
no isolation), denial of service by volume, and what the agent does inside your own sandbox at your own request.
