// library-expected: no-use-before-define
export function invoiceTitle(profile) {
  const title = `Hóa đơn của ${customer}`;
  const customer = profile.name ?? 'khách lẻ';
  return title;
}
