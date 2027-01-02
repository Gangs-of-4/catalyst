/** The add-order form's draft: kept by the board, so closing the sheet or an error never loses it. */
import { normalizeMobile } from "@/features/signup/model";

import type { NewOrder, Order, Product } from "./api";

export type Line = { key: number; product: Product | null; query: string; qty: string };

export type Draft = {
  shop_name: string;
  contact_name: string;
  phone: string;
  notes: string;
  source: "walk_in" | "whatsapp";
  lines: Line[];
  /** One key per order being written: a resend after a lost connection returns the same order. */
  idempotencyKey: string;
  /** A save with this key got no answer, so its order may exist already, as it was typed then. */
  maybeSaved: boolean;
};

let lineKey = 0;
export const newLine = (): Line => ({ key: ++lineKey, product: null, query: "", qty: "1" });
export const newKey = () =>
  typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `k-${Date.now()}-${Math.random().toString(36).slice(2)}`;

export const emptyDraft = (): Draft => ({
  shop_name: "",
  contact_name: "",
  phone: "",
  notes: "",
  source: "walk_in",
  lines: [newLine()],
  idempotencyKey: newKey(),
  maybeSaved: false,
});

export const qtyOf = (l: Line) => (/^\d+$/.test(l.qty.trim()) ? Number(l.qty.trim()) : NaN);

/** Running total of the rows that are complete. */
export const draftTotal = (d: Draft) =>
  d.lines.reduce((sum, l) => (l.product && qtyOf(l) > 0 ? sum + l.product.rate_paise * qtyOf(l) : sum), 0);

const itemsKey = (items: { product_id: number; qty: number }[]) => items.map((i) => `${i.product_id}x${i.qty}`).sort().join();

/** Whether a saved order holds what was sent (the backend tidies spaces and phone numbers). */
export const sameOrder = (o: Order, sent: NewOrder) =>
  itemsKey(o.items) === itemsKey(sent.items) &&
  o.shop_name === sent.shop_name.replace(/\s+/g, " ") &&
  (o.contact_name ?? "") === sent.contact_name &&
  (o.phone ?? "") === (normalizeMobile(sent.phone) ?? "") &&
  (o.notes ?? "") === sent.notes &&
  o.source === sent.source;

export const draftIsEmpty = (d: Draft) =>
  !d.shop_name.trim() && !d.phone.trim() && !d.contact_name.trim() && d.lines.every((l) => !l.product && !l.query.trim());

