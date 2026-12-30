import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { GitHubTokenForm } from "./github-token-form";

const send = vi.fn();
const remove = vi.fn();

function setup(options: { simulated?: boolean; result?: string; stored?: boolean } = {}) {
  send.mockReset();
  remove.mockReset();
  send.mockResolvedValue(undefined);
  remove.mockResolvedValue(undefined);
  render(<GitHubTokenForm locale="en" onSend={send} onRemove={remove} {...options} />);
}

it("clears the token on submission and sends all permissions by default", async () => {
  setup();
  fireEvent.change(screen.getByLabelText("GitHub token"), { target: { value: "sample" } });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Check and save" })));
  expect(screen.getByLabelText("GitHub token")).toHaveValue("");
  expect(send).toHaveBeenCalledWith({ token: "sample", canRead: true, canPush: true, canOpenPr: true });
});

it("clears the token when sending fails", async () => {
  setup();
  send.mockRejectedValue(new Error("failure"));
  fireEvent.change(screen.getByLabelText("GitHub token"), { target: { value: "sample" } });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Check and save" })));
  expect(screen.getByLabelText("GitHub token")).toHaveValue("");
  expect(screen.getByRole("alert")).toBeInTheDocument();
});

it("shows missing permission and simulated mode", () => {
  setup({ simulated: true, result: "missing_can_push" });
  expect(screen.getByText(/simulation/i)).toBeInTheDocument();
  expect(screen.getByText(/missing push permission/i)).toBeInTheDocument();
});

it("requires confirmation before removing the token", async () => {
  setup({ stored: true });
  fireEvent.click(screen.getByRole("button", { name: "Remove token" }));
  expect(remove).not.toHaveBeenCalled();
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Confirm removal" })));
  expect(remove).toHaveBeenCalledOnce();
});

it("sends the selected permissions and keeps the password field private", async () => {
  setup();
  const input = screen.getByLabelText("GitHub token");
  expect(input).toHaveAttribute("type", "password");
  expect(input).toHaveAttribute("autocomplete", "off");
  expect(screen.getByRole("link", { name: /create a fine-grained token/i })).toHaveAttribute(
    "href",
    "https://github.com/settings/personal-access-tokens/new",
  );
  fireEvent.click(screen.getByLabelText("Push changes"));
  fireEvent.change(input, { target: { value: "sample" } });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Check and save" })));
  expect(send).toHaveBeenCalledWith({ token: "sample", canRead: true, canPush: false, canOpenPr: true });
});

it("renders the instructions in Vietnamese", () => {
  render(<GitHubTokenForm locale="vi" onSend={send} onRemove={remove} />);
  expect(screen.getByRole("button", { name: "Kiểm tra và lưu" })).toBeDisabled();
  expect(screen.getByText(/Chỉ chọn kho này/)).toBeInTheDocument();
});
