# Dashboard history transport

The dashboard requests `/api/banks/history/section/series` for product drilldown
and historical-date previews. The legacy `/section` response remains unchanged.
Both use the same selected run inventory, filtering, gap-fill calculation and
coverage metadata. No rows, dates or fields are dropped.

`ar-dashboard-history-dictionary-v1` interns scalar values and row templates.
Each observation names its template, run-date value and optional carry-forward
value. Index `-1` means an absent field; a dictionary entry containing `null`
remains an explicit null. Strings, including exact decimal tokens, remain strings.
The decoder reconstructs independent row objects before existing normalization.

The dashboard and verifier request `grouped=1` on the series endpoint.
Older clients keep the v1 contract and its byte limit. The cache separates
the two requests. Refresh older dashboard tabs to use the new decoder.
The encoder stores three integer indices per row in a flat buffer. It
calculates the v1 byte count before writing the observations and streams
only the chosen representation into a bounded output buffer.
When v1 exceeds the JSON byte limit and the client opts in, the endpoint
tries `ar-dashboard-history-grouped-v2`. It replaces `observations` with
`observation_groups`. Each group stores the date index, carry-forward index
and ordered list of template indices for consecutive rows with that pair.
Groups never span a change in either index. Duplicate templates count as
separate observations. Both the browser and verifier require the expanded
count and carry-forward count to match. The same byte and row limits apply.
The HTTP verifier negotiates gzip and enforces the body limit on both the
wire response and the decoded JSON within its existing request deadline.

Admission limits are 20 MiB JSON, 2,000,000 observations, 100,000 templates,
300,000 scalar values and 64 template columns. Exceeding a limit fails explicitly;
there is no truncation or fallback to the oversized legacy response. Invalid
references, counts, dates, provenance counts and section bindings are rejected.
Public product/release contracts are unaffected by this local HTTP representation.

`npm run verify:pi` uses `--history-mode=series`, which reads and validates the
complete bounded response for each banking section, with a 90-second whole-request
deadline for each history section and a check for the decoder asset. Routine restart checks retain
the compact aggregate mode. The explicit legacy `raw` mode checks HTTP status
only and does not establish successful parsing or drilldown behavior.

Current-day history must match the complete current section on every shared field,
including duplicate multiplicity. A self-consistent truncated or substituted
history response cannot pass by declaring the expected date and a positive count.
The existing projections differ: history-only comparison_rate is retained for
aggregates, while current-only rate_index has no history counterpart. These two
fields are excluded from cross-endpoint comparison; neither endpoint is changed.
