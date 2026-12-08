# Accounts and billing: design record

The website is the Matchplan stack: FastAPI with a SQLite store and workers, and a Next.js front
end (see [website.md](website.md)). [PR #53](https://github.com/OPEXAI-GG/fpl-ai-agent/pull/53) built a separate site on a Cloudflare Worker and D1.
That site is not kept. What follows is its sign-in and Stripe design, carried over so it can be
built on Matchplan when accounts are added. **Nothing here is implemented yet.** It is a design
record, not a feature.

## Product shape proposed in #53

| Tier | Gets | Price (proposal, not validated) |
|---|---|---|
| Free | This week's captain, vice and expected points | £0 |
| Pro monthly | The full plan: transfers, hits, chips, XI, bench order, the horizon | £4.99 a month |
| Season pass | As Pro, until the end of the season | £29.99 once |

The product is advice only. There is no FPL login, and no team is ever changed.

## Sign-in: emailed link, hashed tokens

- A visitor enters an email address and receives a one-use link, valid for 30 minutes. Another
  link can be sent after 60 seconds at the earliest.
- Only SHA-256 hashes of link and session tokens are stored. A database leak therefore gives no
  usable token.
- The session is an `HttpOnly; Secure; SameSite=Lax` cookie that lasts 60 days.
- Emails are trimmed, lower-cased and validated before use.
- Tables: `users` (email, manager id, Stripe customer and subscription, `sub_until`,
  `pass_until`), `login_tokens`, `sessions`.
- On Matchplan these tables go in the web store, with a migration. The anonymous session that
  exists today (`/api/session`) becomes the signed-out state.

## Stripe: REST API, events read back by id

- Stripe is called through its REST API, with no SDK. Prices are found by lookup key
  (`fplsim_pro_monthly`, `fplsim_season_pass`), so price changes need no code change.
- Checkout uses `mode=subscription` for monthly and `mode=payment` for the pass.
  `client_reference_id` carries the user id.
- **The webhook trusts only an event id.** Each posted `evt_…` is fetched back from Stripe with
  the secret key before it is acted on. A forged body therefore has no effect, and no signing
  secret is needed. Signature checking can be added as a second layer.
- **Idempotent:** handled event ids are stored (`stripe_events`), so a retried delivery is
  acknowledged and not applied again.
- Entitlement rules:
  - `checkout.session.completed` or `async_payment_succeeded` with `mode=payment` and
    `payment_status=paid` sets `pass_until` to the season end.
  - Subscription events, and `invoice.paid`, read the subscription back and set
    `sub_until = period end + 3 days grace`, but only while its status is `active`, `trialing`
    or `past_due`. Any other status sets it to 0.
- The customer portal handles cancellations and card changes.

## Rules for building it on Matchplan (from the project's standards)

- Check entitlement on the server for every paid response: the plan endpoint returns the free
  view unless `max(sub_until, pass_until) > now`. Never rely on the front end hiding data.
- Ownership: a signed-in user sees plans only for the manager id on their account, and a cached
  plan never crosses accounts.
- Secrets (`STRIPE_SECRET_KEY` and the email provider key) come only from the environment, and
  never appear in logs.
- Before charging anyone, the following need review: the terms and privacy pages, the 14-day
  cancellation wording on the checkout page, VAT or Stripe Tax, and a domain.

## Why #53 was not merged

Two website stacks would double the work. Matchplan already has the point-in-time forecast
cache, the plan cache, the performance page, check a move, alerts and mini-league mode. The
code of #53 stays reachable from the closed pull request.
