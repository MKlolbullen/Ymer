import { StatusBar } from 'expo-status-bar';
import { StyleSheet, Text, View } from 'react-native';

import { greeting } from './src/lib/greeting';
import { type Palette, radius, space, type, useTheme } from './src/theme';

export default function App() {
  const { colors, dark } = useTheme();
  const styles = makeStyles(colors);
  return (
    <View style={styles.screen}>
      <View style={styles.card}>
        <Text accessibilityRole="header" style={styles.title}>
          {greeting('{{app}}')}
        </Text>
        <Text style={styles.body}>Everything you add shows up here.</Text>
      </View>
      <StatusBar style={dark ? 'light' : 'dark'} />
    </View>
  );
}

function makeStyles(colors: Palette) {
  return StyleSheet.create({
    screen: {
      flex: 1,
      justifyContent: 'center',
      padding: space.lg,
      paddingTop: space.xxxl,
      backgroundColor: colors.bg,
    },
    card: {
      gap: space.sm,
      padding: space.xl,
      borderRadius: radius.lg,
      borderWidth: 1,
      borderColor: colors.border,
      backgroundColor: colors.surface,
    },
    title: { ...type.headline, color: colors.text },
    body: { ...type.body, color: colors.textMuted },
  });
}
