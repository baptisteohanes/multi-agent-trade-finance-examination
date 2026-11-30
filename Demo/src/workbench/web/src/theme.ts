import { useSyncExternalStore } from "react";

/**
 * Light or dark theme, held in memory only. The OS setting (prefers-color-scheme) is the default and is followed live; the in-app switch
 * overrides it for the rest of the page's life. Nothing is stored: a reload returns to the OS setting.
 * The state is module-level, not component state, because `Layout` mounts in several tree positions and would lose the override.
 */
type Mode = "light" | "dark";

let override: Mode | null = null;
const listeners = new Set<() => void>();

function query(): MediaQueryList | null {
  return typeof window !== "undefined" && typeof window.matchMedia === "function" ? window.matchMedia("(prefers-color-scheme: dark)") : null;
}

function osDark(): boolean {
  return query()?.matches ?? false;
}

function effective(): Mode {
  return override ?? (osDark() ? "dark" : "light");
}

function emit(): void {
  for (const l of listeners) l();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  const mq = query();
  mq?.addEventListener("change", listener);
  return () => {
    listeners.delete(listener);
    mq?.removeEventListener("change", listener);
  };
}

function snapshot(): boolean {
  return effective() === "dark";
}

/** The override flips the effective theme; there is no third "system" state in the UI. */
function toggle(): void {
  override = effective() === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", override);
  emit();
}

export function useTheme(): { dark: boolean; toggle: () => void } {
  const dark = useSyncExternalStore(subscribe, snapshot, () => false);
  return { dark, toggle };
}

/** Test hook: forget the override and the attribute. */
export function resetThemeForTests(): void {
  override = null;
  document.documentElement.removeAttribute("data-theme");
  emit();
}
