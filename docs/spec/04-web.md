# 04 · Web app

The rider-facing product. Next.js (App Router), TypeScript in strict mode, Tailwind CSS, deployed on Vercel. Most riders will open it on a phone at a bus stop, so it is designed for a small screen, one hand, and a weak connection.

## 1. Principles

1. **Answer first.** The line page opens with one sentence: "Line 720 ran 95% of its scheduled trips over the past 28 days." Charts come after.
2. **Mobile first.** Design at 360 px wide; scale up. Touch targets at least 44 px.
3. **Plain language.** "Trips that never ran", not "missed-trip rate". Define each term once, with a link to the method page.
4. **Honest numbers.** Show the range next to each rate. Show "not enough data" for suppressed cells, never a zero.
5. **Fast.** Public pages render on the server and are cached; JavaScript is only loaded where interaction needs it.
6. **No third-party trackers.** No ad or analytics scripts that set cookies.

## 2. Stack

| Concern | Choice |
| --- | --- |
| Framework | Next.js, App Router, React Server Components for public pages |
| Language | TypeScript 5.9, `strict: true` plus `noUncheckedIndexedAccess`, no `any`. TypeScript 7 (the native compiler) waits until typescript-eslint and openapi-typescript support it; both cap at 5.x or 6.0 today |
| Styles | Tailwind CSS; design tokens as CSS variables; light and dark themes |
| API client | Types generated from the committed `services/api/openapi.json` into `web/lib/api/schema.ts` (`openapi-typescript`, `make openapi`); CI regenerates and fails on a diff. `lib/api/client.ts` is one typed `apiGet(path, {params, query})`: a missing path parameter or an unknown query parameter is a compile error. Never hand-write response types |
| Server data | `fetch` in server components with `revalidate: 300` |
| Client data (account pages) | TanStack Query |
| Forms | React Hook Form with Zod schemas |
| Charts | Hand-built SVG heatmap; Recharts for the trend line |
| Tests | Vitest and React Testing Library; Playwright for end-to-end |
| Lint and format | ESLint, Prettier, `tsc --noEmit` in CI |

## 3. Routes

| Route | Purpose | Rendering |
| --- | --- | --- |
| `/` | Line search, headline number, count of trips announced as canceled right now, call to action "Get alerts for your commute". Until M5 validates the system numbers against Metro's report (API spec section 4.1), the headline number is left out; the alerts call to action arrives with M3 | Server, per request (API responses cached 60 s) |
| `/lines` | All lines, sortable by reliability (least reliable first; lines without enough data last, never ranked as 0); search by number prefix. Plain links and a GET form | Server, per request (`searchParams`; API response cached 300 s) |
| `/lines/[line]` (`[line]` is the line slug, ADR-028: `/lines/10-48`) | Summary sentence, direction switch, hour × day-type heatmap, 12-week trend, current announced cancellations, "Get alerts for this line" | Server, cached; one statically generated page per line |
| `/lines/[line]/stops/[stopId]` (P1) | Reliability at one stop; next scheduled trips with announced cancellations flagged | Server, cached |
| `/alerts/new` | Three-step commute builder: line and direction, stop, days and time window; then email | Client |
| `/auth/verify` | Reads the token from the URL fragment, posts it, redirects | Client |
| `/account` | Commutes (pause, edit, delete), alert history, delete account | Client, session required |
| `/findings` (P1) | Three findings, each with a chart, an interval, and a method note | Server, cached |
| `/method` | How trips are classified, in plain words; thresholds in force; limitations | Server, per request (API response cached 300 s) |
| `/data` | Dataset downloads, API docs link, attribution | Server, cached |
| `/status` | How completely the archive captured each feed, per Los Angeles day over the past 7 days (a gap can be ours or Metro's; days cut by the window are marked partial; padding buckets are never published), last data refresh. Uptime comes with the M4 monitoring | Server, per request (API response cached 60 s) |
| `/privacy`, `/about` | What is stored and why; who built it; "not affiliated with LA Metro" | Static |

Pages without route parameters render per request rather than at build time, so a web build never needs the API (a VM outage must not block a web deploy). Line pages are generated on first request (ISR). Measured 2026-11-19 on a production build: 8 page loads across home, method, status and lines made 3 API requests, so the fetch `revalidate` cache holds under `force-dynamic`. Each page view is still a server render (no CDN-cached HTML) — the trade-off for build independence. Every page has the four states: `app/loading.tsx` while rendering, an empty message, `app/error.tsx` with retry, and `StaleNotice` once `data_as_of` is over an hour old.

**Sign-in pages as built (2026-12-09):** `/account` shows the sign-in form to a signed-out rider and, once signed in, which email is signed in, with sign out and delete account (a two-step confirmation). `/auth/verify` reads the token from the URL fragment, removes the fragment from the address bar at once (ADR-010), POSTs the token and goes to `/account`; a used or expired link offers a new one, and when the API gives no verdict (unreachable, or a refused origin) the token is kept in memory so "Try again" re-sends it without it ever returning to the URL. A message that replaces the control the rider was using (link sent, signed out, account deleted, the delete warning, a failed link) takes focus, and a field error returns focus to the field. Both render in the browser, because the session cookie is host-only on the API's host (ADR-009): `lib/api/browser.ts` calls the API with `credentials: "include"` and a JSON content type, and gets the API's address as a prop from the server component (`apiBase()`), so the browser bundle needs no build-time variable. The pages use plain React state and `fetch`; TanStack Query, React Hook Form and Zod (section 2) wait until the commute builder needs them. Sign-in only works on the site's own hosts: a Vercel preview isn't an allowed origin. `/alerts/new` and the commute list on `/account` come with commutes.

**Commute list as built (2026-12-27):** a signed-in `/account` lists the rider's commutes (`components/account/CommuteList.tsx`): its name (the label, or the line and window when the label is empty), line and stop, and days and window in words ("Weekdays, 7:15–8:00 AM"; times are the stop's wall-clock times, never converted). Pause and resume are one `PATCH` each; delete has a confirmation step. A commute the API no longer has (404) leaves the list; a lost session (401) returns the page to the sign-in form. With 10 commutes the "Add a commute" link gives way to the limit. The stop shows as its id: the commute response carries no stop name yet. Not built yet from this section and section 4: editing days or the window on `/account` (the rider uses the builder), and the `CommuteCard`'s 28-day reliability. Every update to the list is computed from the newest state, because actions on two commutes can be in flight at once. Day names and AM/PM come from the message file; the dash and comma are punctuation. `lib/api/browser.ts` fills path parameters with the same `buildPath` the server client uses.

Line pages are the search-engine entry point ("is the 720 bus reliable"). Give each a specific title, description, and Open Graph image with the line's headline number.

## 4. Key components

- **`ReliabilityHeatmap`**: 24 hours × 3 day types. Color encodes the share of trips that never ran; each cell is a focusable element with a text label ("Weekdays, 5 PM: 5% of 412 trips never ran, range 4 to 7%"). Suppressed cells are hatched and labeled "not enough data". Includes a "view as table" toggle.
- **`TrendChart`**: weekly announced and unplanned rates, stacked.
- **`CancellationList`**: currently announced cancellations, soonest first, with how far ahead each was announced ("announced 1 h 10 min before departure", or "announced after departure"; ADR-029), the data's `as_of`, a stale warning when the API flags it, and "unavailable" (never an empty list) when it can't load.
- **`LikelyMissingList`** (P1): trips flagged likely missing right now, on the home page and each line page. Labeled "our estimate", with the detector's measured precision and a link to the method page. Never mixed into the announced list.
- **`LinePicker`**, **`StopPicker`**: type-ahead for lines; stops in route order for the chosen direction, with a "use my location" option that never sends coordinates to the server (nearest stop is computed in the browser).
- **`TimeWindowPicker`**: days of week and a start and end time; shows "about N trips are scheduled in this window".
- **`CommuteCard`**: label, line, stop, window, 28-day reliability, pause switch.

Every component that shows data handles four states: loading (skeleton), empty, error (with retry), and stale (`data_as_of` older than 60 minutes shows a notice).

## 5. Commute builder flow

1. Pick a line and direction (headsign shown, not "direction 0").
2. Pick the boarding stop.
3. Pick days and a time window. Show scheduled trips in that window so the rider can confirm.
4. Enter an email. "We'll send a link to confirm. No password."
5. After verification, the commute is created and the rider lands on `/account` with a confirmation and the next scheduled trip.

The unfinished commute is kept in `sessionStorage` (wrapped in try/catch) through the email step, so the rider doesn't re-enter it after clicking the link on the same device. If the link opens on another device, the rider lands on `/alerts/new` signed in and fills the form again. Don't build a server-side draft for this in v1.

**Builder as built (2026-12-27, first part):** `/alerts/new` (`components/commute/CommuteBuilder.tsx`). The line list is fetched on the server; choosing a line loads its directions (shown as "Toward {headsign}"), and choosing a direction loads its stops in route order (named, or "Stop {id}" when unnamed). Then days (weekdays checked to start), a time window at the stop with `<input type="time">`, and an optional name. The window rules and the name's characters are checked before sending, in the rider's words, and again by the API; an error is tied to its field (`aria-invalid`, `aria-describedby`) and that field takes focus, and an error not about one field takes focus itself. A refused save is explained by the problem's title (already saved, at the limit, a stop no longer on the line, the form not accepted, or try again later). A line's directions or stops that fail to load offer "Try again". `/account?saved=1` confirms the save once and removes `?saved=1` from the address bar. A saved commute goes to `/account?saved=1`, which confirms it. A line page's "Get alerts for line {name}" opens the builder on that line (`?line=`), and the home page links to it. An answer for an earlier line or direction choice is ignored. A signed-out rider sees the sign-in form in place of the save button, rendered outside the builder's own form (forms can't nest; the first version nested them, so asking for a link also submitted the builder). **Draft through sign-in as built (2026-12-27):** asking for the link first checks the commute and keeps it in `sessionStorage` (`lib/commuteDraft.ts`; guarded, and anything that isn't a draft is ignored). After `/auth/verify` signs the rider in, it saves the draft and goes to `/account?saved=1`; if it was already saved or the rider is at the limit (a 409), to `/account` with the draft cleared; if the save fails otherwise, the draft stays and `/alerts/new` fills itself in from it (days, window and name first; the stop only if the line still serves it). The builder clears the draft after its own save settles it, and signing out or deleting the account clears it too. A link opened on another device finds no draft, and the rider fills the form again. **Not built yet:** showing the scheduled trips in the window (step 3) and the next scheduled trip on `/account`, which need an API for trips at a stop; type-ahead for lines (a native `<select>` jumps by typing) and "use my location" for stops.

## 6. Accessibility (WCAG 2.2 AA)

- Color is never the only signal: heatmap cells have text labels and a table view.
- Contrast at least 4.5:1 for text in both themes.
- Full keyboard operation; visible focus; logical heading order; form errors announced and tied to their fields.
- `prefers-reduced-motion` respected.
- Automated checks with axe in Playwright on every page; manual screen-reader pass on the commute builder in M5.

## 7. Performance budgets

| Measure | Budget (line page, mid-range phone, slow 4G) |
| --- | --- |
| Largest Contentful Paint | ≤ 2.5 s |
| Cumulative Layout Shift | ≤ 0.1 |
| Interaction to Next Paint | ≤ 200 ms |
| JavaScript shipped on public pages | ≤ 180 KB compressed |
| Lighthouse performance and accessibility | ≥ 90 |

Lighthouse CI runs on every PR against the Vercel preview and fails the build under budget.

**Measured 2026-11-19 (PR #54, production build, `next start`):** the line page loads 8 scripts, 179 KB gzip. About 1.2 KB is this app's code; the rest is the Next.js 16 and React 19 runtime that every App Router page loads, even one with no client components. The original 120 KB budget couldn't be met with the stack this spec chooses, so the owner raised it to 180 KB on 2026-12-04: what the framework costs, with almost no room for code of our own. The alternative, keeping 120 KB and replacing Next.js, would have meant rewriting every M2 page to save bytes that are cached after the first visit.

## 8. Measurement without tracking

- Product counts come from the database: signups, active commutes, alerts sent, unsubscribes.
- Page views use a cookie-less, aggregate-only counter (`VERIFY` the hosting platform's built-in analytics terms; otherwise a tiny first-party endpoint that increments daily counters and stores no identifiers).
- A one-question feedback link in alert emails ("Was this alert useful? Yes / No") opens a small page that posts to `POST /v1/alerts/feedback` (P1; API spec, section 4.3).

## 9. Internationalization (P2)

Structure copy for translation from the start: no hard-coded strings in components; all text in message files. If Spanish ships, it covers the UI, alert emails, and the method page, and a fluent speaker reviews it before launch.

## 10. Tests

- **Unit and component:** heatmap labels and suppressed cells; pickers; form validation; time formatting in `America/Los_Angeles` regardless of the viewer's timezone.
- **End-to-end (Playwright, against a local stack with seeded data and the file email adapter):**
  1. Find a line and read its reliability
  2. Build a commute, confirm by email link, see it in the account
  3. Receive an alert for a seeded cancellation, unsubscribe with one click
  4. Delete the account
- **Visual check** at 360 px and 1280 px for the line page.

## 11. Layout (`web/`)

```text
web/
├── app/                 # routes (see section 3)
├── components/          # ui/ (buttons, inputs), charts/, commute/, layout/
├── lib/                 # api client (generated), time.ts, format.ts
├── messages/            # en.json (es.json if P2)
├── tests/  e2e/
└── next.config.ts  tailwind.config.ts  tsconfig.json
```
