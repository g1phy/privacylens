/**
 * Render / behavior tests for <ThemeToggle />.
 *
 * We exercise:
 *   • initial render respects the store's theme
 *   • clicking flips the theme and writes <html class="dark"> + localStorage
 *   • aria-pressed + aria-label reflect the current state
 *   • icon swap is visible in the rendered DOM (sun vs moon)
 *
 * Intentionally doesn't use @testing-library/jest-dom — the project
 * doesn't configure it today, and the native `expect` API is enough
 * for these assertions.
 */
import { describe, it, expect, beforeEach } from "vitest";
import { render, fireEvent, cleanup } from "@testing-library/react";
import { ThemeToggle } from "../../src/components/common/ThemeToggle";
import { useThemeStore } from "../../src/stores/themeStore";
import { THEME_STORAGE_KEY } from "../../src/lib/theme";

function getToggle(container: HTMLElement): HTMLButtonElement {
  const btn = container.querySelector<HTMLButtonElement>(
    '[data-testid="theme-toggle"]',
  );
  if (!btn) throw new Error("theme-toggle not rendered");
  return btn;
}

beforeEach(() => {
  cleanup();
  localStorage.clear();
  document.documentElement.classList.remove("dark");
  delete document.documentElement.dataset.theme;
  useThemeStore.setState({ theme: "light" });
});

describe("ThemeToggle — render", () => {
  it("renders a native button element (keyboard-accessible by default)", () => {
    const { container } = render(<ThemeToggle />);
    const btn = getToggle(container);
    expect(btn.tagName).toBe("BUTTON");
    expect(btn.type).toBe("button");
  });

  it("aria-pressed is 'false' when light", () => {
    const { container } = render(<ThemeToggle />);
    expect(getToggle(container).getAttribute("aria-pressed")).toBe("false");
  });

  it("aria-pressed is 'true' when dark", () => {
    useThemeStore.setState({ theme: "dark" });
    const { container } = render(<ThemeToggle />);
    expect(getToggle(container).getAttribute("aria-pressed")).toBe("true");
  });

  it("aria-label names the *action*, not the current state", () => {
    const { container } = render(<ThemeToggle />);
    expect(getToggle(container).getAttribute("aria-label")).toBe(
      "Switch to dark theme",
    );
  });
});

describe("ThemeToggle — interaction", () => {
  it("click flips light → dark and writes the DOM class", () => {
    const { container } = render(<ThemeToggle />);
    fireEvent.click(getToggle(container));
    expect(useThemeStore.getState().theme).toBe("dark");
    expect(document.documentElement.classList.contains("dark")).toBe(true);
  });

  it("click flips dark → light and strips the DOM class", () => {
    useThemeStore.setState({ theme: "dark" });
    document.documentElement.classList.add("dark");
    const { container } = render(<ThemeToggle />);
    fireEvent.click(getToggle(container));
    expect(useThemeStore.getState().theme).toBe("light");
    expect(document.documentElement.classList.contains("dark")).toBe(false);
  });

  it("click persists the choice to localStorage", () => {
    const { container } = render(<ThemeToggle />);
    fireEvent.click(getToggle(container));
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
  });

  it("re-renders the aria state after a toggle", () => {
    const { container } = render(<ThemeToggle />);
    expect(getToggle(container).getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(getToggle(container));
    expect(getToggle(container).getAttribute("aria-pressed")).toBe("true");
    expect(getToggle(container).getAttribute("aria-label")).toBe(
      "Switch to light theme",
    );
  });
});

describe("ThemeToggle — icon swap", () => {
  /*
   * Not a visual regression test — we just confirm the component's JSX
   * graph renders the correct icon in each theme. The sun has a <circle>
   * element; the moon does not.
   */
  it("renders the sun icon in dark mode (next click returns to light)", () => {
    useThemeStore.setState({ theme: "dark" });
    const { container } = render(<ThemeToggle />);
    expect(container.querySelector("circle")).not.toBeNull();
  });

  it("renders the moon icon in light mode (next click enters dark)", () => {
    useThemeStore.setState({ theme: "light" });
    const { container } = render(<ThemeToggle />);
    expect(container.querySelector("circle")).toBeNull();
  });
});
