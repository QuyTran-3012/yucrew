export function normalizeRepositoryUrl(value: string): string | null {
  if (value.length > 512 || /[\s\x00-\x1f\x7f%\\?#]/.test(value)) return null;
  const match =
    /^(?:https:\/\/github\.com\/|git@github\.com:|ssh:\/\/git@github\.com\/)([a-z\d](?:[a-z\d-]{0,37}[a-z\d])?)\/([a-z\d_-][a-z\d._-]{0,99})$/i.exec(
      value,
    );
  if (!match) return null;
  const owner = match[1].toLowerCase();
  const repository = match[2].replace(/\.git$/i, "").toLowerCase();
  if (!repository || repository.includes("..") || owner.includes("--") || repository === ".") return null;
  return `https://github.com/${owner}/${repository}`;
}
