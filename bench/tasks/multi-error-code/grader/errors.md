# Error codes

The sync service reports a failure with one of these codes.

| Code  | Name             | Retry | Meaning                                |
|-------|------------------|-------|----------------------------------------|
| E100  | invalid_request  | no    | The request body could not be read.    |
| E101  | unauthorized     | no    | The token is missing or has expired.   |
| E120  | rate_limited     | yes   | Too many requests in the last minute.  |
| E103  | not_found        | no    | The record does not exist.             |
| E1020 | upstream_timeout | yes   | The upstream service did not answer.   |
| E1021 | upstream_refused | no    | The upstream service refused the call. |

## Retrying

A client waits before it retries `E120`: 30 seconds times the attempt number.
`E1020` is retried after 2 seconds times the attempt number, on another upstream.
`E1021` is not retried, but the next request goes to another upstream.
Every other code is final.
