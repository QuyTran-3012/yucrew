// library-expected: no-unsafe-finally
export async function exportRows(file, rows) {
  try {
    await file.write(rows);
    return { ok: true };
  } finally {
    await file.close();
    return { ok: true };
  }
}
