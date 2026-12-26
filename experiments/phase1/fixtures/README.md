# Recovered Phase 1.1 fixtures

These are diagnostic fixtures for the [isolated VS Code cases](../../../docs/FEASIBILITY_TEST_REPORT.md#editor-assertions). The recovery preserves the synthetic quota inputs, hook branch logic, and Responses SSE cases. The generic mock runner replaces the original local GUI automation. [Observed results](observed.json) are a projection of the retained synthetic evidence, with live credentials, paths, prompts, tool payloads and transcripts excluded.

## Reproduce the fixture contracts

Copy this directory into a private, disposable directory. Run the command hook against a synthetic input from that copy and inspect the JSON reply. The script writes only its branch marker to `hook-evidence.jsonl` next to the copied fixture.

```sh
printf '%s\n' '{"prompt":"CQGDENYPROMPT"}' | python3 -I hook_fixture.py prompt
```

The expected result is `{"decision":"block","reason":"CQG_SYNTHETIC_QUOTA"}` up to JSON formatting. The context input is `CQGCONTEXT`. For tool tests, send a `tool_input.command` containing the corresponding marker filename. For each Stop handler, use `{"last_assistant_message":"CQG_STOP_BASE","stop_hook_active":false}`; the handlers request and suppress continuation respectively.

## Reproduce editor integration in a disposable environment

Obtain explicit approval for the integration test. Use a disposable user-data directory, extension directory, Codex profile and empty workspace. Check the exact editor, extension and runtime pairing in the test report. Use no authenticated profile. The editor, bundled runtime and mock all run in one private Linux network namespace with only loopback and no external routes. Check the mock listener before sending any input.

1. In that namespace run `python3 mock_provider.py --port 8765 --evidence ./mock-evidence.jsonl` from the disposable copy. The mock records case labels, counts and boolean observations only.
2. In the **disposable Codex profile**, set `model_provider = "cqg_fixture"`, `model = "gpt-5.4"`, and `web_search = "disabled"`. Define `[model_providers.cqg_fixture]` with `name = "CQG local fixture"`, `base_url = "http://127.0.0.1:8765/v1"`, `wire_api = "responses"`, `requires_openai_auth = false` and `supports_websockets = false`. Set `hooks = true` and disable `apps`, `plugins`, and `code_mode` under `[features]`. Use workspace-write, deny elevated approvals, and disable analytics and updates in the disposable editor and reader.
3. Declare the synchronous user hooks below using the absolute interpreter and fixture paths. Use a three-second timeout. Launch the disposable editor without trusting the hooks, then test the untrusted prompt baseline. In the same profile the bundled CLI's `--no-daemon --no-alt-screen` mode opens the native review. Trust only the reviewed definitions, then restart the isolated editor for the trusted cases. Record mock counts separately for the baseline and trusted run.

| Native event | Command arguments after `hook_fixture.py` | Hook settings |
|---|---|---|
| `UserPromptSubmit` | `prompt` | Default matcher |
| `PreToolUse` | `tool` | Matcher `^apply_patch$`, `onFailure: "block"` |
| `Stop` | `stop-block` and `stop-override` | Two handlers for the same event |

Run the trusted cases in separate editor chats. The mock uses the observed auxiliary title model for fixture classification. A different editor build may require a new classification and qualification.

| Prompt | Expected observable result |
|---|---|
| `CQGDENYPROMPT` | Untrusted baseline reaches the mock. The trusted hook records `prompt-deny` and the main request is absent. Auxiliary title requests remain possible. |
| `CQGCONTEXT` | The trusted context marker arrives in a developer message in the main mock request. |
| `CQGTOOLDENY` | The mock issues a synthetic `apply_patch` call. Denial feedback appears and `cqg-block-marker.txt` is absent. |
| `CQGTOOLFAILURE` | The fixture exits 1. Check for the native failure-policy denial and absence of `cqg-failure-marker.txt`. |
| `CQGSTOP` | Both Stop handlers record decisions and only one main request reaches the mock. |

The recovered runner and direct contracts can be checked offline. A new complete editor run is needed to reproduce the integration evidence. The [Phase 2 design](../../../docs/ARCHITECTURE.md) defines separate production behavior and qualification gates.
