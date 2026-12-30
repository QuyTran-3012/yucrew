import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
type Props = {
  name: string;
  items: string[];
  draft: string;
  setDraft: (value: string) => void;
  add: () => void;
  remove: (value: string) => void;
  error: string;
  addLabel: string;
  removeLabel: string;
};
export function ProjectList({
  name,
  items,
  draft,
  setDraft,
  add,
  remove,
  error,
  addLabel,
  removeLabel,
}: Props) {
  return (
    <div>
      <label className="block">
        {name}
        <Input
          className="block w-full"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              add();
            }
          }}
        />
      </label>
      <Button variant="secondary" onClick={add}>
        {addLabel}
      </Button>
      {error && <p role="alert">{error}</p>}
      <ul>
        {items.map((item) => (
          <li key={item}>
            {item}{" "}
            <Button variant="ghost" size="sm" onClick={() => remove(item)}>
              {removeLabel} {item}
            </Button>
          </li>
        ))}
      </ul>
    </div>
  );
}
