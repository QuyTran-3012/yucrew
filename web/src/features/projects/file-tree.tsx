import type { BootstrapPreview } from "@/lib/studio-client";
import { Button } from "@/components/ui/button";

export function FileTree({
  files,
  select,
  selected,
}: {
  files: BootstrapPreview["files"];
  select: (path: string) => void;
  selected: string | null;
}) {
  function branch(prefix: string) {
    const entries = [
      ...new Set(
        files.filter((f) => f.path.startsWith(prefix)).map((f) => f.path.slice(prefix.length).split("/")[0]),
      ),
    ];
    return (
      <ul className="pl-4">
        {entries.map((name) => {
          const path = prefix + name;
          const file = files.find((f) => f.path === path);
          return (
            <li key={path}>
              {file ? (
                <Button
                  type="button"
                  variant="ghost"
                  aria-label={`${path} (${file.size} B)`}
                  aria-current={selected === path ? "true" : undefined}
                  className={`h-auto whitespace-normal break-all text-left ${selected === path ? "bg-selected text-selected-foreground" : ""}`}
                  onClick={() => select(path)}
                >
                  {name} ({file.size} B)
                </Button>
              ) : (
                <details open>
                  <summary className="break-all">{name}</summary>
                  {branch(path + "/")}
                </details>
              )}
            </li>
          );
        })}
      </ul>
    );
  }
  return branch("");
}
