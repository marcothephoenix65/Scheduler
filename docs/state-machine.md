# Job State Machine

## States

- `PENDING`: scheduled for future execution at `runAt`.
- `AVAILABLE`: ready to be claimed by a worker.
- `LEASED`: currently owned by a worker lease.
- `SUCCEEDED`: completed successfully.
- `RETRY_WAIT`: failed attempt scheduled for retry.
- `DEAD_LETTERED`: permanently failed or retry budget exhausted.

## Lifecycle

```text
enqueue due now      enqueue future
      |                    |
      v                    v
  AVAILABLE             PENDING
      |                    |
      | due claim          | due claim
      +---------+----------+
                v
              LEASED
             /  |  \
            /   |   \
           v    v    v
   SUCCEEDED  RETRY_WAIT  DEAD_LETTERED
                  |
                  | due claim
                  v
                LEASED
```

Expired leases remain represented as `LEASED` until a later claim request
reclaims them for a new worker. That reclaim is a `LEASED -> LEASED` ownership
transfer and creates a new execution attempt.

## Transition Rules

| From | To | Trigger |
| --- | --- | --- |
| none | `AVAILABLE` | Enqueue with no future `runAt` |
| none | `PENDING` | Enqueue with future `runAt` |
| `AVAILABLE` | `LEASED` | Worker claim |
| `PENDING` | `LEASED` | Worker claim after `runAt` is due |
| `RETRY_WAIT` | `LEASED` | Worker claim after retry `runAt` is due |
| `LEASED` | `LEASED` | Claim by another worker after lease expiration |
| `LEASED` | `SUCCEEDED` | Current lease owner reports success |
| `LEASED` | `RETRY_WAIT` | Current lease owner reports transient failure with attempts left |
| `LEASED` | `DEAD_LETTERED` | Permanent failure or exhausted attempts |
| `DEAD_LETTERED` | `AVAILABLE` | Admin requeue (resets `attemptCount` to 0, clears lease/error fields, preserves `runAt`) |

## Lease Rules

- `LEASED` rows must have `leaseOwner` and `leaseExpiresAt`.
- Heartbeat, success, and failure require the current `workerId`.
- Heartbeat, success, and failure fail when the lease is expired.
- Expired leases are recovered during claim, not by a background sweeper.

## Terminal States

`SUCCEEDED` is terminal.

`DEAD_LETTERED` is terminal for worker processing, but an operator can explicitly
requeue it through `POST /api/dlq/jobs/{job_id}/requeue`.
