// return nằm trong hàm con của finally, nên không thay kết quả của hàm ngoài.
export async function exportRows(file, rows, listeners) {
  try {
    await file.write(rows);
    return { ok: true };
  } finally {
    await file.close();
    listeners.forEach((listener) => {
      if (!listener.active) return;
      listener.closed();
    });
  }
}
