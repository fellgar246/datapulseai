# LLM cassettes

Cassettes use the SHA-256 hash of a canonical JSON request as their filename. Each one stores a format version, the request, and the provider-neutral response with token usage and cost.

The smoke cassette contains a synthetic Claude Messages response produced through the adapter using a mocked HTTP transport. Its prompt is `Reply with the word ready.` and the response is `ready`. The replay test uses the file with HTTP disabled.
