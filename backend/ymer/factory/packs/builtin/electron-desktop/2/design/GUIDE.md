The app is for a paying customer and must look professionally designed, not like a
default HTML page or a tutorial. Follow these rules in every task that touches the UI.

Design system
- renderer/theme.css is the design system: colour, type, space, radius and shadow tokens, light
  and dark palettes, and styles for the base elements and a few classes. It is already in
  the app. renderer/index.html links it first, before styles.css: <link rel="stylesheet" href="theme.css">. Never delete it or replace it with another CSS framework.
- If the architecture has a "Design direction", set the palette in renderer/theme.css to it
  (accent colour, warm or cool greys, radius) in your first UI task. Keep every text and
  background pair at 4.5:1 contrast or more in both palettes; the design check measures
  --color-text, --color-text-muted, --color-accent, --color-danger and --color-success
  on --color-bg and --color-surface, and --color-on-accent on --color-accent.
- Everywhere else use the tokens: var(--color-...), var(--space-...), var(--text-...),
  var(--radius-...), var(--shadow-...). No literal colours (#hex, rgb(), named colours),
  no pixel font sizes, no inline style attributes for look and feel. A few raw values
  are allowed; the design check fails the build past a dozen.
- Classes ready to use: container, container-narrow, app-header, app-main, page-header,
  brand, nav (aria-current="page" marks the current link), stack (stack-sm, stack-lg),
  cluster, spread, grid, card, list, table-wrap, field, form-row, hint, field-error,
  btn-secondary, btn-ghost, btn-danger, btn-sm, badge (badge-success, badge-warning,
  badge-danger), alert (alert-success, alert-warning, alert-error), empty-state,
  skeleton, muted, small, visually-hidden. Plain button, input, select, textarea,
  table and label elements are already styled. Add your own classes in the app's own
  stylesheet, built from the tokens.

Layout and hierarchy
- Every page: an app header (product name, then navigation when there is more than one
  page), then a main area in a container with a page header (one h1 and the page's main
  action). Headings go in order (h1, h2, h3) without skipping.
- One primary button per view; other actions use btn-secondary or btn-ghost; destructive
  actions use btn-danger and ask for confirmation in the page, not with alert().
- Group related content in cards or lists; use the spacing scale for every gap, and more
  space between groups than inside them. Keep text lines under about 75 characters.
- Lay out mobile first: it must work at 320px wide without sideways scrolling (wrap wide
  tables in table-wrap), then use the room on wider screens (grid, two columns).

States: every view that loads, lists or saves data shows each state on purpose
- Loading: a skeleton or a short "Loading ..." line, never a blank screen.
- Empty: an empty-state with a heading, one sentence on what goes here and the button
  that adds the first item. Never an empty table or "No data".
- Error: an alert-error that says what went wrong and what to do next, kept next to
  what failed. Form errors sit under their field (field-error, aria-invalid="true" on
  the input, aria-describedby pointing to the message).
- Success: confirm what happened (a short alert-success, or the new item showing up).
- Disable a submit button while its request runs, and say what it is doing.

Accessibility (the design check enforces the first four)
- <html lang="..."> and <meta name="viewport" content="width=device-width,
  initial-scale=1"> on every HTML page, and a meaningful <title>.
- Every input, select and textarea has a visible <label> (for/htmlFor, or wrapping it).
  A placeholder is not a label.
- Every button and link has a name a screen reader can read: visible text, or
  aria-label for an icon-only button. Every img has alt (alt="" when decorative).
- Keep the focus outline: never set outline: none on :focus without a replacement.
- Use real elements: button for actions, a for navigation, table for tabular data,
  ul/ol for lists, form with a submit button for forms (Enter must work).
- Status is shown with text or an icon as well as colour.

Copy
- Write for the product's users, in their words: specific headings ("Upcoming trips",
  not "Data"), buttons that say what they do ("Save trip", not "Submit"), and helpful
  empty and error messages. No lorem ipsum, "TODO", "Hello world" or "Welcome to my app".
- Numbers, dates and money formatted for people (Intl.NumberFormat, Intl.DateTimeFormat).

Do not use outside fonts, icon fonts, CDNs or images from the internet: builds and the
app's checks have no network. Use the system font stack in the tokens, Unicode symbols
or small inline SVGs with currentColor for icons.
