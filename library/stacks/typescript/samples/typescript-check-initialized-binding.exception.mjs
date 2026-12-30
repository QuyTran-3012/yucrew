// Khai báo hàm được đưa lên đầu phạm vi, nên gọi trước vẫn có giá trị.
export function invoiceTitle(profile) {
  return `Hóa đơn của ${customerName(profile)}`;
}

function customerName(profile) {
  return profile.name ?? 'khách lẻ';
}
