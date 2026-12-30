import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { SimulatedAction } from "./simulated-badge";

const studio = vi.hoisted(() => ({ value: {} as object }));
vi.mock("@/lib/studio-provider", () => ({ useStudio: () => studio.value }));

it.each([
  [{ client: { simulation: {} }, snapshot: null }, true],
  [{ client: {}, snapshot: { simulated: true } }, true],
  [{ client: {}, snapshot: { simulated: false } }, false],
  [{ client: {}, snapshot: null }, false],
])("labels an action as simulated only when it is", (value, shown) => {
  studio.value = value;
  render(
    <LocaleProvider>
      <SimulatedAction />
    </LocaleProvider>,
  );
  expect(screen.queryByText("Simulated") !== null).toBe(shown);
});
