/** Shapes returned by the Twiggy backend (mirrors backend/app/models.py). */

export type Diet = "veg" | "jain" | "eggetarian" | "nonveg";
export type VegType = "veg" | "egg" | "nonveg";
export type OrderStatus = "PLACED" | "ACCEPTED" | "PREPARING" | "OUT_FOR_DELIVERY" | "DELIVERED" | "CANCELLED";

export const DIETS: { value: Diet; label: string }[] = [
  { value: "veg", label: "Veg" },
  { value: "jain", label: "Jain" },
  { value: "eggetarian", label: "Eggetarian" },
  { value: "nonveg", label: "Non-veg" },
];
export const ALLERGENS = ["dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"] as const;
export const CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Pune", "Chennai"] as const;
export const ORDER_STEPS: OrderStatus[] = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];

export interface Profile {
  user_id: string;
  email: string | null;
  name: string;
  diet: Diet;
  allergens: string[];
  city: string;
  address_line: string;
  default_budget: number;
}

export interface CartItem {
  dish_id: string;
  name: string;
  unit_price: number;
  quantity: number;
  line_total: number;
  veg_type: VegType;
  spice_level: number;
  allergens: string[];
}

export interface Cart {
  restaurant: { id: string; name: string; is_open: boolean } | null;
  items: CartItem[];
  item_count: number;
  subtotal: number;
  delivery_fee: number;
  total: number;
  eta_minutes: number | null;
  budget: number;
  over_budget: boolean;
  session_allergens: string[];
}

export interface OrderLine {
  dish_id: string;
  name: string;
  unit_price: number;
  quantity: number;
  line_total: number;
}

export interface Preview {
  confirmation_id: string;
  restaurant: { id: string; name: string; is_open: boolean };
  items: OrderLine[];
  subtotal: number;
  delivery_fee: number;
  total: number;
  eta_minutes: number;
  requires_high_value_ack: boolean;
  high_value_threshold: number;
  delivery_address: string;
  budget: number;
  over_budget: boolean;
  max_total?: number | null;
  limit?: number;
  over_limit?: boolean;
  session_allergens: string[];
  expires_at: string;
}

export interface Order {
  id: string;
  restaurant_id: string;
  restaurant_name: string;
  status: OrderStatus;
  items: OrderLine[];
  subtotal: number;
  delivery_fee: number;
  total: number;
  eta_minutes: number;
  estimated_delivery_at: string;
  simulated_delivery_at: string | null;
  demo_time_compressed: boolean;
  delivery_address: string;
  placed_at: string;
  cancelled_at: string | null;
  can_cancel: boolean;
  events: { status: OrderStatus; at: string }[];
}

export interface OrderSummary {
  id: string;
  restaurant_name: string;
  status: OrderStatus;
  total: number;
  item_count: number;
  placed_at: string;
}

export interface OrderList {
  orders: OrderSummary[];
}

export interface ConversationSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  turns: number;
}

export interface ChatMessage {
  id: number;
  role: "user" | "assistant" | "tool";
  turn: number | null;
  content: Record<string, unknown>;
  created_at: string;
  latency_ms?: number | null;
  llm_provider?: string | null;
}

export interface ConversationDetail {
  id: string;
  title: string;
  messages: ChatMessage[];
}

export interface Suggestion {
  text: string;
  kind: string;
}

export interface McpTokenInfo {
  id: string;
  created_at: string;
  expires_at: string | null;
  revoked: boolean;
  active: boolean;
}

export interface McpTokenIssued {
  id: string;
  token: string;
  created_at: string;
  expires_at: string | null;
}

export interface TurnUsage {
  latency_ms: number;
  llm_provider: string;
  llm_model: string;
  tool_calls: number;
}
