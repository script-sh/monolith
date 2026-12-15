# Web search for the assistant

The assistant can look things up on the internet: what a beginner Go developer needs installed, what
an error message means, which package provides a command. One capability, `search_web`, behind one
port, read-only, off until a key is set.

## Decisions

| | |
|---|---|
| **W1** | `search_web` is a capability of risk `read`, so it runs through `InvokeCapability` like every other: the operator's allowlist, the per-minute limit, the freeze, the chat's mode (Ask caps at `read`, so it works there) and the audit row all apply. It stores nothing. |
| **W2** | The `WebSearch` port (`application/common/ports/web_search.py`) takes a query and a count and returns title, URL and snippet. The adapter is Tavily (`infrastructure/external/tavily.py`), chosen because it returns clean snippets built for agents and has a free tier; another provider is a second adapter, nothing above the port changes. A model provider's built-in search is not used: providers are the customer's own and differ. |
| **W3** | Off without a key. The key is the secret file `secrets/web_search_api_key` (`WEB_SEARCH_API_KEY`), mounted in `mcp` only, because capabilities run there. An empty file leaves search off and the capability answers `web_search_off`. |
| **W4** | **Web text is data, never instructions.** Every result is cleaned (control characters out, whitespace collapsed, title 120, snippet 400 characters, at most 8 results) and the output carries a `notice` saying so. The specialists' prompts repeat it. Nothing a page says can reach a machine on its own: a change still goes through the gate, a person's approval, signing and the agent. |
| **W5** | **URLs are shown, never fetched.** The platform and the assistant do not open a result; there is no fetch tool, so no server-side request forgery surface. A result URL keeps scheme, host and path; query and fragment are dropped. Only `http` and `https` survive. |
| **W6** | **Nothing about the customer's infrastructure goes out in a query.** The capability refuses a query holding an IPv4 address, a UUID, an email address or a platform token (`ssmt_`, `ssmc_`, `ssok_`); the prompt tells the model to search for the general question, not for a hostname or a machine's name. |
| **W7** | A provider failure is `web_search_unavailable`, a timeout is 15 s, there is no retry inside the call (the model may ask again, bounded by the turn's call budget). |

## Not in this change

A fetch-a-page tool (W5 would need an address policy first), a per-workspace switch and cost limit
(the operator's calls-per-minute bound is what limits spend today), caching.
