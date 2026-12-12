# Billing: Stripe and Paddle

Ymer's team gets paid by customers who came in through the customer portal. Workspace
owners ask for a payment from a customer project (a deposit, a milestone, a final invoice,
or a monthly or yearly subscription for hosting and maintenance). The customer pays on the
payment provider's own page from their private project page. Webhooks tell Ymer what
happened.

The roadmap has no billing ticket. Its closest one is YM-10-06 (quotas and cost
attribution). This is built as a phase of its own, on the customer portal (PR 85) and its
emails (PR 124).

## Two providers, one interface

| | Stripe | Paddle |
|---|---|---|
| Who sells | Your Stripe account. Tax is up to you, or Stripe Tax | Paddle, as merchant of record: it works out, collects and pays sales tax and VAT, and invoices in its own name |
| Checkout | Stripe Checkout (hosted by Stripe) | Paddle.js overlay on Ymer's own page `/pay/paddle/<id>` |
| Self-service for subscriptions | Stripe customer portal | Paddle customer portal |
| Keys | `YMER_STRIPE_SECRET_KEY`, `YMER_STRIPE_WEBHOOK_SECRET` | `YMER_PADDLE_API_KEY`, `YMER_PADDLE_WEBHOOK_SECRET`, `YMER_PADDLE_CLIENT_TOKEN`, `YMER_PADDLE_ENVIRONMENT` (`sandbox` or `production`) |

Both can be set up at once. A provider is *configured* when all its keys are set.
`YMER_BILLING_PROVIDER` picks the server's default:

- `auto` (the default) uses Stripe when configured, else Paddle, else nothing.
- `stripe` or `paddle` picks one.
- `fake` uses a stand-in checkout page on this server with no keys. It is meant for
  development, and production refuses it.
- `off` turns payments off.

A workspace owner can pick another configured provider, and a default currency, under
**Customer portal → Payments**. Each payment request stores the provider that collects
it, so changing the default never strands a running subscription.

Code: `backend/ymer/billing/` (`base.py` holds the interface and money helpers,
`stripe.py`, `paddle.py` and `fake.py` the providers, `service.py` the rules),
`backend/ymer/api/billing.py` the routes, models in `backend/ymer/models/billing.py`
(migration 0035), and the frontend in `frontend/src/portal/Payments.tsx` and `billing.ts`.
Neither provider's SDK is a dependency: each adapter makes a few direct REST calls.

## The flow

1. **The team asks.** In a portal factory's Customer section, an owner fills in what the
   payment is for, the amount, the currency, how often (once, monthly or yearly), and what
   waits for it. The customer sees it on their page and gets an email.
2. **The customer pays.** **Pay** asks Ymer for a checkout. Ymer opens one with the provider
   and returns its link: a Stripe Checkout Session, or a Paddle transaction whose
   `checkout.url` is Ymer's `/pay/paddle/<id>` page. The same link is offered again for 23
   hours. A new one expires the old one (Stripe), so a customer cannot pay twice by
   accident.
3. **The provider tells Ymer.** `POST /api/billing/webhooks/stripe` and `.../paddle` check
   the signature, refuse events signed more than `YMER_BILLING_WEBHOOK_TOLERANCE` seconds
   ago (300 by default), and apply the event.
4. **The customer comes back.** The checkout returns to `/portal/return?payment=<id>`. The
   private portal link is never sent to the provider: the browser tab keeps it in
   `sessionStorage` and returns the customer to their project.

## Gates

A payment request can hold a step back until it is paid:

- **Approving the brief** (a deposit before work starts): `POST .../approve` answers 409
  and names the payment.
- **Delivery**: the customer's release download and every deploy of the app (by the team,
  or on the customer's acceptance) wait. Delivery also waits for anything approval waits
  for.

A request withdrawn before anyone paid it no longer holds anything back. A one-time
payment refunded in full, an overdue subscription, or a subscription that ran and then
ended holds it back again. A partial refund, or a refund of one subscription payment,
does not.

A payment refunded in full and a subscription that ended can no longer be paid, so
nothing the customer does clears them, and a later payment with the same gate does not
either (it may be for another amount or purpose). The gate's message says so, and an
owner lets the payment go with **Stop waiting for it** on the payment
(`POST .../payments/<id>/waive`). The request keeps its status and its payments; it only
stops holding its step back. Until then the customer's portal says the download is on
hold and that the team can open it (`delivery_waits_for_team`), instead of asking for a
payment they cannot make.

A subscription counts as paid once its first payment arrives, not when the provider first
reports it running. If the customer accepted a release while delivery waited, the payment
that clears the way deploys it, when the team turned automatic deploys on. An owner who
stops waiting for the last payment delivery waited for starts the same deploy, unless
the team decided otherwise already:

- that release (or a newer one) was live before, or a person closed its deploy by taking
  the app down, stopping the deploy while it waited, or clearing away or giving up an
  unfinished move to it on an SSH server; or
- after the customer accepted, the team took the app down or stopped a waiting deploy,
  whichever release that deploy was of. (A deploy by hand takes the place of the waiting
  deploy of the accepted release, so stopping it stops both.)

Then nothing is deployed, and the app stays down until someone deploys it by hand. A
release the customer accepts after the app was taken down is deployed, unless that
release (or a newer one) had been live before, as that acceptance would have deployed it
without the hold. Clearing away an unfinished move to
an older release while no app was live does not count either: it takes no app down, and
it has to happen before anything can be deployed. A deploy that only failed is tried
again. A deploy that was queued before a refund checks the payment again when it starts
and just before it goes live; one stopped that way is deployed again by hand once paid.

## Webhooks are applied once, in any order

- `billing_events` is unique per provider and event id, so a delivery sent again is
  answered `duplicate` and changes nothing.
- `billing_payments` is unique per provider and payment id. Stripe's
  `checkout.session.completed` and the first `invoice.paid` of a subscription name the
  same invoice, so they count once.
- The first payment is recognised by `paid_at` being empty, not by status, so a
  subscription event that arrives before the checkout event changes nothing.
- An event is matched to its request by Ymer's id in the provider's metadata (Stripe
  `metadata.payment_request_id`, Paddle `custom_data`), then by checkout, subscription or
  payment id. Paddle renewals carry no custom data and are matched by subscription.
- A Stripe refund names the PaymentIntent of its charge. A one-time payment is recorded
  under that id. A subscription's payment is recorded under its invoice, which the charge
  names only on API versions before `2025-03-31.basil`. On later versions Ymer asks Stripe
  which invoice the PaymentIntent paid (`GET /v1/invoice_payments`, once per delivery, and
  only when the refund matches nothing Ymer knows). Stripe is waiting for its webhook's
  answer meanwhile, so the lookup gives up after 5 seconds without an answer (sooner when
  `YMER_BILLING_TIMEOUT` is lower). If Stripe cannot be asked, or does not answer in that
  time, the refund is answered 503 and not kept, so it comes again later.
- A subscription the provider ended stays ended, even when its first payment arrives
  later; a failed attempt of an invoice that was paid is ignored; an older Stripe refund
  total never lowers a newer one.
- Events Ymer did not create are answered 200 and ignored. Signature failures get 400.
  An error while applying an event gets 5xx, so the provider delivers it again. A refund
  that arrives before its payment is answered 503 and not kept, so it comes again later.
- Withdrawing a request, or opening a new payment page for it, first closes the old one at
  the provider (Stripe expires the session, Paddle cancels the draft transaction). If that
  fails, nothing changes and the team or customer tries again.
- `YMER_BILLING_PROVIDER=off` stops new payment requests only. Webhooks, payment pages and
  subscription management keep working through the providers whose keys are set.
- A factory page or workspace with a running subscription, or with an open subscription
  checkout that could start one, cannot be deleted until it is stopped or withdrawn, so
  Ymer never loses the handle to end it.

Events handled:

- **Stripe:** `checkout.session.completed`, `.async_payment_succeeded`,
  `.async_payment_failed` and `.expired`; `invoice.paid` and `invoice.payment_failed`
  (both the old `invoice.subscription` and the new `invoice.parent.subscription_details`
  payload shapes); `customer.subscription.created`, `.updated` and `.deleted`;
  `charge.refunded`.
- **Paddle:** `transaction.completed` and `transaction.payment_failed`;
  `subscription.created`, `.updated`, `.activated`, `.past_due`, `.paused`, `.resumed`
  and `.canceled`; `adjustment.created` and `.updated` (approved refunds).

## Who can do what

- Workspace owners ask for payments, stop subscriptions, stop waiting for a payment that
  can no longer be paid, and change the provider and currency.
- Members who can see the factory see its payments.
- The customer sees their own payments, but never provider ids or error details.

Audit events: `billing.request`, `billing.cancel`, `billing.waive`, `billing.paid` and
`billing.settings`.

## Setting it up

1. Put the keys in `ymer.env` (see `docs/production.md`), restart, and run
   `ymerctl compose exec api flask --app wsgi billing-check`. It lists each provider, says
   whether it is in test mode, and prints the webhook address to register.
2. **Stripe:** Developers → Webhooks → add an endpoint at
   `https://<your domain>/api/billing/webhooks/stripe`. Select the events listed above,
   and copy its signing secret into `YMER_STRIPE_WEBHOOK_SECRET`. To allow
   self-service, turn on the customer portal under Settings → Billing → Customer portal.
   A restricted key must also be allowed to read invoices: Ymer asks Stripe which
   invoice a refunded subscription payment belongs to. Without that permission Stripe
   refuses the question, Ymer answers each such refund 503 and logs a warning ("Could
   not ask stripe which payment refund ... is of"), and Stripe delivers it again until
   it gives up (after about three days in live mode). The refund is counted when the
   event comes again after the key was given the permission; if Stripe has stopped
   trying, resend it from Stripe's dashboard (within 15 days of the refund) or with
   `stripe events resend <event id> --webhook-endpoint=<endpoint id> --live` (within 30;
   leave out `--live` for a sandbox event, and without `--webhook-endpoint` the CLI sends
   it to its own local endpoint, not to Ymer). Refunds of other things sold in the same Stripe
   account are answered 503 in the same way: Ymer has to look those up too before it
   can ignore them.
3. **Paddle:** Developer tools → Notifications → new destination at
   `https://<your domain>/api/billing/webhooks/paddle`, with the events above. Copy its
   secret key into `YMER_PADDLE_WEBHOOK_SECRET`. Create a client-side token for
   `YMER_PADDLE_CLIENT_TOKEN`. In production, get your domain approved under Checkout →
   Website approval (sandbox approves it by itself).
4. `YMER_PUBLIC_URL` must be the https address customers use, because return links and
   Paddle's checkout page start with it.

## What was not tried against a live account

No Stripe or Paddle keys were available while this was built. The adapters were tested
against a local stand-in for each provider's HTTP API, which records what Ymer sends.
Webhooks were tested signed with each provider's documented scheme, and the whole flow
was tested with the fake provider. Before taking real money:

- Run one payment and one subscription in Stripe test mode and in Paddle sandbox with
  real webhooks.
- Check the Paddle.js overlay on `/pay/paddle/<id>`.
- Check the customer portals of both providers.
- Refund one subscription payment in Stripe test mode and check that Ymer shows it as
  refunded.

Known limits:

- A refund of a Stripe *subscription* payment that reaches Ymer before the payment itself
  (its `invoice.paid` was still being retried, after an outage, say) matches nothing and
  is not counted. A refund of a one-time payment waits for its payment.
- Partial refunds are summed per payment. A one-time request turns `refunded` (and holds
  its step back again) only when every payment has been refunded in full; subscription
  refunds and partial refunds never restore a gate by themselves.
- Amounts are kept in the currency's smallest unit as Stripe counts it. Icelandic krónur
  are asked for whole (Stripe charges no fractions of ISK) and sent in hundredths.
  Ugandan shillings are sent as whole units, as Stripe's zero-decimal list has them, but
  Stripe's "special cases" table says UGX is sent in hundredths like ISK: try one
  test-mode charge before asking a customer for UGX.
- Prices are sent as one-off ("non-catalog") prices, so nothing has to be set up in either
  provider's product catalog. Coupons, trials and quantity changes are out of scope.
- When a payment is let go at the same moment as the customer accepts a release, or as
  another payment of the same customer is let go, each may still see the other as
  unfinished, and then neither starts the automatic deploy. Nothing is published that
  should not be and no money is affected: deploy the accepted release by hand.
- A Stripe restricted key that may not read invoices makes refunds Ymer has to look up
  answer 503 until the key is fixed (setup step 2).
