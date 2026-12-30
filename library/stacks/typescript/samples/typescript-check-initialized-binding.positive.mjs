export function invoiceTitle(profile) {
  const customer = profile.name ?? 'khách lẻ';
  const title = `Hóa đơn của ${customer}`;
  return title;
}
