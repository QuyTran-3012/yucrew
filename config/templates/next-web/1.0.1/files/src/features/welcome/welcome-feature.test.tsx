import { describe, expect, it } from "vitest";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { WelcomeFeature } from "./welcome-feature";

describe("welcome feature", () => {
  it("renders the welcome action", () => {
    const markup = renderToStaticMarkup(<WelcomeFeature />);
    expect(markup).toContain("Welcome");
    expect(markup).toContain("Get started");
  });
});
