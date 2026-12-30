import { screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { open } from "./test-support";

it("directs version changes to Agent Registry", async () => {
  open("?tab=versions");
  expect(await screen.findByText(/Versions are approved and rolled back in/)).toHaveTextContent(
    "Versions are approved and rolled back in Agent Registry.",
  );
  expect(screen.getByRole("link", { name: "Agent Registry" })).toHaveAttribute("href", "/workspace/agents");
  expect(screen.queryByRole("button", { name: /^(Activate|Roll back)$/ })).not.toBeInTheDocument();
});
