export type Sku = { id: string; name: string; price: number; stock: number; active: boolean };
export type Product = { id: string; name: string; status: string; skus: Sku[] };
export type CartLine = {
  sku: string;
  product: string;
  option: string;
  unit_price: number;
  quantity: number;
  amount: number;
  available: boolean;
};
export type Cart = { lines: CartLine[]; total: number };
export type OrderRow = { id: string; status: string; total: number; currency: string };

export const ORDER_STATUS: Readonly<Record<string, string>> = {
  pending_payment: "결제 대기",
  paid: "결제 완료",
  fulfilled: "이행 완료",
  cancelled: "취소",
  refund_required: "환불 필요",
  refunded: "환불 완료",
};

export const won = (n: number): string => `${n.toLocaleString("ko-KR")}원`;
