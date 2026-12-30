export interface Catalog {
  find(id: string): Promise<string | null>;
}

export async function loadItem(catalog: Catalog, id: string): Promise<string> {
  if (!id.trim()) throw new Error('id required');
  const item = await catalog.find(id);
  if (item === null) throw new Error('not found');
  return item;
}
