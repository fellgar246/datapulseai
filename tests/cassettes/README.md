# LLM cassettes

Cassettes use the SHA-256 hash of a canonical JSON request as their filename. Each one stores a format version, the request, and the provider-neutral response with token usage and cost.

The smoke cassette contains a synthetic Claude Messages response produced through the adapter using a mocked HTTP transport. Its prompt is `Reply with the word ready.` and the response is `ready`. The replay test uses the file with HTTP disabled.

The seven ShopFlow triage cassettes also use synthetic Claude Messages responses from a mocked transport. Each contains observed incident signals and an authored triage decision. The duplicate-order case includes an open incident to merge into. The replay tests build the same requests through the triage prompt and validate every response.
