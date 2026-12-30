import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { navigate } from "./navigate";
vi.mock("./navigate", () => ({ navigate: vi.fn() }));
import { LoginForm } from "./login-form";
it("shows a throttled login with the wait time and never echoes the password", async () => {
  const secret = ["sample", "value"].join("-");
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(new Response(null, { status: 429, headers: { "Retry-After": "7" } })),
  );
  render(<LoginForm />);
  fireEvent.change(screen.getByLabelText(/password/i), { target: { value: secret } });
  fireEvent.click(screen.getByRole("button", { name: /sign in/i }));
  await waitFor(() => expect(screen.getByText(/7 seconds/i)).toBeVisible());
  expect(screen.getByRole("button", { name: /sign in/i })).toBeDisabled();
  expect(document.body.textContent).not.toContain(secret);
  vi.unstubAllGlobals();
});

it("clears and focuses an invalid password", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status: 401 })));
  render(<LoginForm />);
  const field = screen.getByLabelText(/password/i);
  fireEvent.change(field, { target: { value: "wrong" } });
  fireEvent.click(screen.getByRole("button", { name: /sign in/i }));
  await screen.findByText(/incorrect password/i);
  expect(field).toHaveValue("");
  expect(field).toHaveFocus();
  expect(screen.getByRole("button", { name: /sign in/i })).toBeDisabled();
  vi.unstubAllGlobals();
});

it.each([
  ["/requests?view=all", "/requests?view=all"],
  ["//unsafe.example", "/overview"],
])("navigates safely for next %s", async (next, expected) => {
  history.replaceState(null, "", `/login?next=${encodeURIComponent(next)}`);
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status: 204 })));
  render(
    <LocaleProvider>
      <LoginForm />
    </LocaleProvider>,
  );
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "value" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
  await waitFor(() => expect(navigate).toHaveBeenCalledWith(expected));
  vi.unstubAllGlobals();
});
it("recovers after an unreachable service and shares both languages", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(new Response(JSON.stringify({ available: false }), { status: 200 }))
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce(new Response(null, { status: 204 }));
  vi.stubGlobal("fetch", fetcher);
  render(
    <LocaleProvider>
      <LoginForm />
    </LocaleProvider>,
  );
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "value" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
  await screen.findByText(/Unable to reach/);
  fireEvent.click(screen.getByRole("button", { name: /Switch to Vietnamese/ }));
  expect(screen.getByLabelText("Mật khẩu")).toBeVisible();
  expect(localStorage.getItem("aegisflow.locale")).toBe("vi");
  fireEvent.change(screen.getByLabelText("Mật khẩu"), { target: { value: "value" } });
  fireEvent.click(screen.getByRole("button", { name: "Đăng nhập" }));
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(3));
  vi.unstubAllGlobals();
  localStorage.clear();
});
it("ends the countdown and enables a filled form", async () => {
  vi.useFakeTimers();
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(new Response(null, { status: 429, headers: { "Retry-After": "2" } })),
  );
  render(<LoginForm />);
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "value" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "value" } });
  await act(async () => {
    vi.advanceTimersByTime(1000);
  });
  expect(screen.getByRole("status")).toHaveTextContent("Please wait");
  await act(async () => {
    vi.advanceTimersByTime(1000);
  });
  expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
  expect(screen.getByRole("status")).toHaveTextContent("try again now");
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("opens a local session automatically and safely follows next", async () => {
  history.replaceState(null, "", "/login?next=%2Frequests");
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(new Response(JSON.stringify({ available: true }), { status: 200 }))
    .mockResolvedValueOnce(new Response("{}", { status: 200 }));
  vi.stubGlobal("fetch", fetcher);
  render(<LoginForm />);
  await waitFor(() => expect(navigate).toHaveBeenCalledWith("/requests"));
  expect(fetcher).toHaveBeenCalledTimes(2);
  vi.unstubAllGlobals();
});

it("offers a button after sign-out and falls back if local sign-in fails", async () => {
  sessionStorage.setItem("yucrew.signed-out", "1");
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(new Response(JSON.stringify({ available: true }), { status: 200 }))
    .mockResolvedValueOnce(new Response(null, { status: 403 }));
  vi.stubGlobal("fetch", fetcher);
  render(<LoginForm />);
  fireEvent.click(await screen.findByRole("button", { name: "Open YuCrew" }));
  expect(await screen.findByLabelText("Password")).toBeVisible();
  vi.unstubAllGlobals();
});

it("falls back to the password form when automatic sign-in fails", async () => {
  sessionStorage.clear();
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(new Response(JSON.stringify({ available: true }), { status: 200 }))
    .mockResolvedValueOnce(new Response(null, { status: 403 }));
  vi.stubGlobal("fetch", fetcher);
  render(<LoginForm />);
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
  expect(screen.getByLabelText("Password")).toBeVisible();
  vi.unstubAllGlobals();
});
