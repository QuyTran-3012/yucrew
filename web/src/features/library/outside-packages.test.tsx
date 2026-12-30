import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { apiError } from "@/lib/api/errors";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import { outsideChanged } from "@/lib/library-outside";
import { StudioProvider } from "@/lib/studio-provider";
import { OutsidePackages } from "./outside-packages";

type Client = ReturnType<typeof createHarness>["client"];
const show = (client: Client) =>
  render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <OutsidePackages />
      </StudioProvider>
    </LocaleProvider>,
  );
async function setAside(user: ReturnType<typeof userEvent.setup>, name: string, reason: string) {
  await user.click(await screen.findByRole("button", { name: `Set aside: ${name}` }));
  const dialog = screen.getByRole("dialog");
  expect(within(dialog).getByRole("button", { name: "Set aside" })).toBeDisabled();
  await user.type(within(dialog).getByLabelText("Reason"), reason);
  await user.click(within(dialog).getByRole("button", { name: "Set aside" }));
}
beforeEach(() => localStorage.setItem("aegisflow.locale", "en"));
afterEach(() => {
  cleanup();
  localStorage.clear();
});

it("lists what plans chose, sets one aside with a reason and brings it back", async () => {
  const user = userEvent.setup();
  const { client } = createHarness();
  const changed = vi.fn();
  window.addEventListener(outsideChanged, changed);
  show(client);
  const link = await screen.findByRole("link", { name: "REQ-082" });
  expect(link).toHaveAttribute("href", "/requests/REQ-082");
  await setAside(user, "date-fns", "  Intl is enough ");
  expect(await screen.findByText("date-fns was set aside.")).toBeInTheDocument();
  expect(changed).toHaveBeenCalledTimes(1);
  expect(await screen.findByText("Set aside (2)")).toBeInTheDocument();
  expect(screen.getByText("Reason: Intl is enough")).toBeInTheDocument();
  await user.click(screen.getByText("Set aside (2)"));
  await user.click(screen.getByRole("button", { name: "Bring back: date-fns" }));
  expect(await screen.findByText("date-fns is back on the list.")).toBeInTheDocument();
  expect(await screen.findByRole("button", { name: "Set aside: date-fns" })).toBeInTheDocument();
  window.removeEventListener(outsideChanged, changed);
});

it("keeps packages a project already had apart, without any action", async () => {
  const { client } = createHarness();
  show(client);
  const group = (await screen.findByText("Already in a project (1)")).closest("details")!;
  expect(within(group).getByText("nanoid")).toBeInTheDocument();
  expect(within(group).queryByRole("button")).not.toBeInTheDocument();
});

it("says so when nothing is waiting and hides actions from a reader", async () => {
  const { client } = createHarness();
  const result = await client.libraryOutside();
  if (result.kind !== "done") throw Error("fixture");
  client.libraryOutside = async () => ({
    kind: "done",
    value: {
      packages: result.value.packages.filter((p) => p.state === "set_aside"),
      open: 0,
      canChange: false,
    },
  });
  show(client);
  expect(await screen.findByText(/Nothing to add/)).toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

it("sends the same key again after a lost answer and a new one after a change", async () => {
  const user = userEvent.setup();
  const { client } = createHarness();
  const real = client.libraryOutsideSetAside;
  const keys: string[] = [];
  let lose = true;
  client.libraryOutsideSetAside = async (input) => {
    keys.push(input.key);
    const answer = await real(input);
    if (lose) {
      lose = false;
      throw apiError("response_lost");
    }
    return answer;
  };
  show(client);
  await setAside(user, "date-fns", "No");
  expect(await screen.findByText(/It is not clear whether this was saved/)).toBeInTheDocument();
  await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Set aside" }));
  expect(await screen.findByText("date-fns was set aside.")).toBeInTheDocument();
  await setAside(user, "python-slugify", "No");
  await screen.findByText("python-slugify was set aside.");
  expect(keys[0]).toBe(keys[1]);
  expect(keys[2]).not.toBe(keys[1]);
});

it("reloads after a conflicting change and offers to read again after a failure", async () => {
  const user = userEvent.setup();
  const { client } = createHarness();
  client.libraryOutsideSetAside = async () => ({ kind: "stale", currentRevision: 3 });
  const read = client.libraryOutside;
  let calls = 0;
  client.libraryOutside = () => {
    calls++;
    return calls === 1 ? Promise.reject(Error("load")) : read();
  };
  show(client);
  await user.click(await screen.findByRole("button", { name: "Try again" }));
  await setAside(user, "date-fns", "No");
  expect(await screen.findByText(/Someone just changed this/)).toBeInTheDocument();
  await waitFor(() => expect(calls).toBe(3));
});
