# Access control

## Roles

| Action | Owner / admin | Accountant | Client user |
|---|---|---|---|
| Create clients, invite, assign, remove people | Yes | No | No |
| See a client | All in the firm | Assigned only | Assigned only |
| Upload, inspect, ask, retry | Yes | Assigned | Own workspace |
| Delete documents | Yes | Assigned | No |
| Read another user's chats | No | No | No |

## Each request

1. Session cookie → user.
2. `resolve_client(user, client)` returns firm and role, or nothing → `404`. The firm is never read from the request.
3. The query runs in a transaction that sets `app.user_id`, `app.firm_id` and `app.client_id` with `set_config(..., true)`. The setting ends with the transaction, so a pooled connection cannot leak it.
4. Policies require matching firm and client **and** a live membership check (`can_access_client`). Missing context matches no rows.

Steps 2 and 4 are independent. Forgetting a filter in application code returns nothing instead of another client's data.

## Database roles

| Role | Can | Cannot |
|---|---|---|
| Migration admin | Change the schema | Be used by the app: only the one-shot migration container has its password |
| `pd_api` | Work inside policies | Own tables, bypass RLS, write pages or chunks |
| `pd_worker` | Read all queue rows; read and write documents of the current job | Read users, firms, invites or chats; bypass RLS |
| `pd_definer` | Own seven narrow lookup functions | Log in |

Tables use `FORCE ROW LEVEL SECURITY`. At startup the app checks its own role and exits if it is a superuser, has `BYPASSRLS` or owns tables.

**Limit of RLS:** it protects against missing filters. Code that could run arbitrary SQL could also set the context, so queries are always parameterised and the application check stays mandatory.

## Invites

256-bit random token, stored as a hash, valid 48 hours, revocable. Role, firm and client come from the stored invite. Acceptance is one conditional `UPDATE` plus the membership insert in one function, so two simultaneous clicks cannot both succeed. It also requires the matching email and that the inviter is still an admin. An invite never changes an existing role. Opening the link does not use it.

## Other protections

- **Citations and files:** links contain IDs only; every open repeats steps 1 to 4. Responses are `private, no-store`.
- **Cache:** consulted only after access is confirmed; keys contain firm and client.
- **CSRF:** SameSite cookie plus a required custom header.
- **Uploads:** type is taken from the bytes; storage paths are built from UUIDs; filenames are display text.
- **Prompt injection:** document text is passed as data to a model with no tools and no other client's content; its output must match a schema and quote the supplied passages. This limits damage but cannot stop a document from containing a false statement, which would be shown with its source.
