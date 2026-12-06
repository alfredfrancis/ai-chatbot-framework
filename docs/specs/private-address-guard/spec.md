# Private address guard for user-chosen URLs

## User story

As the person who runs AI Chatbot Framework for a team, I want the addresses members type in (remote MCP
servers, the sign-in endpoints those servers name, a model server address) to reach only the public internet,
so that a member can't use the app's own process to probe or call internal services, the database, Redis, the
Docker proxy or the cloud's metadata address.

Reported privately as a server-side request forgery in the remote MCP OAuth flow: a member saves a remote server
whose metadata points at internal URLs, starts sign-in, and the app requests them and returned up to 300
characters of a refused registration's answer. Connection failures were unhandled 500s, which also told open
ports from closed ones.

## Acceptance criteria

- [x] Every request the app makes to a user-chosen URL resolves the host once, refuses it when any address is not
      public (loopback, private, link-local incl. 169.254.169.254, shared, reserved, multicast, and IPv6 forms that
      carry one: mapped, 6to4, Teredo, NAT64), and connects to the address it checked (no DNS rebinding).
- [x] Every redirect hop is checked.
- [x] HTTPS still verifies the certificate against the host name.
- [x] Through an environment proxy (HTTP(S)_PROXY), the host is still checked first.
- [x] `ACF_ALLOW_PRIVATE_HOSTS` lets the operator allow host names, addresses or CIDR ranges, or `*` for all.
- [x] Remote MCP: the server URL, the protected-resource metadata, the issuer's metadata, the registration and
      token endpoints, the MCP connection itself, and token refresh.
- [x] A user's model server address is refused on save and before every model call; the server's own
      `ACF_LLM_BASE_URL` is never checked.
- [x] A refused registration or token request shows the status only; the body is logged, never returned.
- [x] An unreachable endpoint, a non-JSON answer or one without `client_id` / `access_token` is a 400 with a
      clear message, not a 500.
- [x] Error state: a refused connection shows "Not working" and says the address is on a private network and
      that an administrator can allow it.
- [x] An architecture test fails if `oauth.py` or `mcp_client.py` builds an HTTP client without a transport.

## Out of scope

- OIDC single sign-on: its issuer is set by an admin, not a member.
- Pinning the address of a user's model server: the provider library connects, so the address is checked
  before each call but a DNS answer could still change between the check and the connection.
- stdio MCP servers: they run in the sandbox, behind `deploy/sandbox-firewall.sh`.

## Evidence

| Criterion | Proven by |
|---|---|
| Address rules, allowance | `backend/tests/test_netguard.py::test_private_and_special_addresses_are_not_public`, `::test_public_addresses_are_public`, `::test_allowance_by_name_by_range_and_everything`, `::test_a_host_with_any_private_address_is_refused` |
| Pinning, TLS, redirects, proxy | `::test_transport_connects_to_the_address_it_checked`, `::test_tls_to_the_checked_address_verifies_the_name`, `::test_transport_checks_every_redirect`, `::test_transport_through_a_proxy_still_checks_the_host` |
| Reported flow | `::test_sign_in_metadata_pointing_at_a_private_address_is_refused`, `::test_sign_in_registration_endpoint_on_a_private_address_is_refused`, `::test_a_refused_registration_does_not_show_the_answer`, `::test_token_request_to_a_private_address_is_refused`, `::test_a_private_server_url_is_refused` |
| No 500s | `::test_an_unreadable_registration_is_a_400_not_a_500`, `::test_an_unreachable_registration_endpoint_is_a_400_not_a_500` |
| MCP connection | `::test_listing_a_private_server_reports_it_without_connecting`, `frontend/e2e/connections.spec.ts` › "a connection to a private network address is refused" |
| Model address | `::test_a_private_model_server_address_is_refused_on_save`, `::test_a_private_model_server_address_is_refused_when_used`, `::test_the_servers_own_model_address_is_not_checked`, `frontend/e2e/settings.spec.ts` › "a model server address on a private network is refused" |
| Architecture rule | `backend/tests/test_architecture.py::test_user_chosen_urls_go_through_netguard`, `::test_rules_catch_violations` |
