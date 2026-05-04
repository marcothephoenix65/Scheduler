# Job State Machine

## Lifecycle

```text
PENDING -> AVAILABLE -> LEASED -> SUCCEEDED
  ^          ^          |
  |          |          v
  |          +---- RETRY_WAIT -> AVAILABLE
  |                     |
  |                     v
  +------------- lease expiration
                        DEAD_LETTERED
```

## States

- `PENDING`: scheduled for future execution at `run_at`
- `AVAILABLE`: ready to be claimed by a worker
- `LEASED`: currently claimed by a worker lease
- `SUCCEEDED`: completed successfully
- `RETRY_WAIT`: failed attempt scheduled for retry
- `DEAD_LETTERED`: failed permanently after retry policy

## Transition Notes

- `PENDING` becomes `AVAILABLE` once schedule is due.
- `AVAILABLE`, due `PENDING`, and due `RETRY_WAIT` work become `LEASED` during claim.
- `LEASED` returns to `AVAILABLE` if lease expires before a terminal ack.
- Failed work moves to `RETRY_WAIT` or `DEAD_LETTERED` based on attempts and failure type.
- `SUCCEEDED` and `DEAD_LETTERED` are terminal states for V1.
