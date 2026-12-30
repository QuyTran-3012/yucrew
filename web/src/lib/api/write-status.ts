type Status = "retrying" | "lost" | null;
let lost = false;
const retrying = new Set<symbol>();
const listeners = new Set<() => void>();
let status: Status = null;
function update() {
  const next = lost ? "lost" : retrying.size ? "retrying" : null;
  if (next === status) return;
  status = next;
  listeners.forEach((listener) => listener());
}
export const writeStatus = {
  subscribe(listener: () => void) {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  },
  getSnapshot: () => status,
  retry(id: symbol) {
    retrying.add(id);
    update();
  },
  finish(id: symbol, result: "lost" | "success" | "other") {
    retrying.delete(id);
    if (result === "lost") lost = true;
    if (result === "success") lost = false;
    update();
  },
  dismiss() {
    lost = false;
    update();
  },
};
