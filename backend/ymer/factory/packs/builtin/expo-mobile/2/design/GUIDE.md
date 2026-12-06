The app is for a paying customer and must look and feel like a well-made native app, not
a tutorial. Follow these rules in every task that touches the UI.

Design system
- src/theme.ts is the design system: light and dark palettes, a 4-point spacing scale,
  radii, text styles and the smallest touch target, with useTheme() to read the palette
  that matches the phone's light or dark setting. It is already in the app; import from
  it (for example `import { useTheme, space, type } from '../theme'`). Never delete it.
- If the architecture has a "Design direction", set the palettes in src/theme.ts to it
  (accent colour, warm or cool greys, radius) in your first UI task. Keep every text and
  background pair at 4.5:1 contrast or more in both palettes; the design check measures
  text, textMuted, accent, danger and success on bg and surface, and onAccent on accent.
- Everywhere else use the theme: colours from useTheme().colors, spacing from space,
  sizes from type and radius. No literal colours ('#hex', 'rgb(...)', named colours) in
  screens or components; the design check fails the build past a dozen. Build styles
  that need colours inside the component (a small makeStyles(colors) with
  StyleSheet.create, or style arrays), and set the StatusBar style from the theme.

Layout and hierarchy
- Every screen: a clear title (accessibilityRole="header", type.headline or type.title),
  content with space.lg page padding, and one primary action. Respect the safe area at
  the top and bottom (padding of space.xxl at the top is enough without libraries).
- One primary button per screen: a Pressable with the accent background, onAccent text,
  radius.md and minHeight touchTarget. Secondary actions: surface background with a
  border. Destructive actions: danger colour, and ask before deleting.
- Lists use FlatList with separators or cards (surface, radius.lg, border), and
  keyExtractor. Group related content; more space between groups than inside them.
- Pressables give feedback: a pressed style (accentPressed or surfaceMuted) through the
  style function `({ pressed }) => [...]`.

States: every screen that loads, lists or saves data shows each state on purpose
- Loading: an ActivityIndicator with a short label, never a blank screen.
- Empty: a centred title, one sentence on what goes here and the button that adds the
  first item. Never an empty list on its own.
- Error: a message in the danger colour that says what went wrong and what to do next,
  next to what failed; form errors sit under their field.
- Success: confirm what happened (a short message, or the new item showing up).
- Disable a button while its work runs (disabled, and a lower opacity).

Accessibility (the design check enforces the first two)
- Every Pressable and TextInput has a name: accessibilityLabel (or visible Text inside a
  Pressable), and Pressables have accessibilityRole="button". Every Image has alt or
  accessibilityLabel.
- Touch targets are at least touchTarget (48) points high, with hitSlop for small icons.
- Text uses the type scale (16 or larger for body text) and is allowed to scale with the
  phone's text size; do not set allowFontScaling={false}.
- Status is shown with text or an icon as well as colour.

Copy
- Write for the product's users, in their words: specific titles ("Today's workouts",
  not "Data"), buttons that say what they do ("Log workout", not "Submit"), and helpful
  empty and error messages. No lorem ipsum, "TODO", "Hello world" or "Welcome to my app".
- Numbers, dates and money formatted for people (Intl.NumberFormat, toLocaleDateString).

Do not add fonts, icon packs or images from the internet: builds have no network and
the app may use React Native core components only. Use Unicode symbols for icons.
