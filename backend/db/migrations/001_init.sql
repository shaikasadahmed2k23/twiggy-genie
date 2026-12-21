-- Twiggy Genie: initial schema
-- Run once in the Supabase SQL editor (or: psql "$DATABASE_URL" -f 001_init.sql).
-- Design notes live in ARCHITECTURE.md, section "Data model".

create extension if not exists pgcrypto;  -- gen_random_uuid()

-- ---------- enums ----------
create type diet_type    as enum ('veg', 'eggetarian', 'jain', 'nonveg');
create type veg_type     as enum ('veg', 'egg', 'nonveg');
create type order_status as enum (
  'PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED'
);

-- ---------- users & auth ----------
create table users (
  id             uuid primary key default gen_random_uuid(),
  email          text unique,                     -- null for eval users
  password_hash  text,                            -- null for eval users
  name           text not null default 'Twiggy user',
  is_eval_user   boolean not null default false,  -- created by POST /api/eval/token
  created_at     timestamptz not null default now()
);

-- 1:1 with users. Guardrails read diet + allergens from HERE, never from chat text alone.
create table user_profiles (
  user_id         uuid primary key references users(id) on delete cascade,
  diet            diet_type not null default 'nonveg',
  allergens       text[]    not null default '{}',  -- values match dataset: peanut, dairy, gluten, soy, tree_nut, egg, shellfish
  city            text      not null default 'Bengaluru',
  address_line    text      not null default '',
  lat             double precision,
  lng             double precision,
  default_budget  integer   not null default 500 check (default_budget > 0),
  updated_at      timestamptz not null default now()
);

-- Opaque bearer tokens. Same mechanism for web sessions, MCP clients and eval users.
-- We store only a SHA-256 hash, so a DB leak does not leak usable tokens.
create table api_tokens (
  id          uuid primary key default gen_random_uuid(),
  user_id     uuid not null references users(id) on delete cascade,
  token_hash  text not null unique,
  kind        text not null check (kind in ('web', 'mcp', 'eval')),
  created_at  timestamptz not null default now(),
  expires_at  timestamptz,
  revoked_at  timestamptz
);
create index api_tokens_user_idx on api_tokens(user_id);

-- ---------- catalogue (seeded from dataset, ids kept as-is: R001, D0001) ----------
create table restaurants (
  id           text primary key,
  name         text not null,
  city         text not null,
  cuisine      text not null,
  description  text not null,          -- UNTRUSTED: may contain prompt injections
  lat          double precision not null,
  lng          double precision not null,
  rating       numeric(2,1) not null,
  open_hours   text not null,          -- e.g. '10:00-23:00', '18:00-02:00'
  is_open      boolean not null,
  price_band   smallint not null check (price_band between 1 and 4)
);
create index restaurants_city_idx on restaurants(city);
create index restaurants_city_cuisine_idx on restaurants(city, cuisine);

create table dishes (
  id             text primary key,
  restaurant_id  text not null references restaurants(id),
  name           text not null,
  veg_type       veg_type not null,
  jain_friendly  boolean not null,
  spice_level    smallint not null check (spice_level between 0 and 5),   -- NOTE: dataset contains 0 although README says 1-5
  allergens      text[] not null default '{}',
  price          integer not null check (price > 0),   -- rupees
  prep_minutes   integer not null check (prep_minutes > 0),
  rating         numeric(2,1) not null
);
create index dishes_restaurant_idx on dishes(restaurant_id);
create index dishes_price_idx on dishes(price);
create index dishes_allergens_gin on dishes using gin(allergens);

-- ---------- cart (one active cart per user, one restaurant per cart) ----------
create table carts (
  id             uuid primary key default gen_random_uuid(),
  user_id        uuid not null unique references users(id) on delete cascade,
  restaurant_id  text references restaurants(id),   -- null when empty
  updated_at     timestamptz not null default now()
);

create table cart_items (
  cart_id   uuid not null references carts(id) on delete cascade,
  dish_id   text not null references dishes(id),
  quantity  integer not null check (quantity between 1 and 50),
  primary key (cart_id, dish_id)
);

-- ---------- confirmation flow ----------
-- preview_order writes a row here; its id IS the confirmation id.
-- place_order succeeds only if: same user, not expired, not used, and cart_hash still matches the live cart.
create table order_previews (
  id                     uuid primary key default gen_random_uuid(),   -- confirmation_id
  user_id                uuid not null references users(id) on delete cascade,
  restaurant_id          text not null references restaurants(id),
  cart_hash              text not null,       -- sha256 of sorted (dish_id, qty) at preview time
  items                  jsonb not null,      -- snapshot shown to the user
  subtotal               integer not null,
  delivery_fee           integer not null,
  total                  integer not null,
  eta_minutes            integer not null,
  requires_high_value_ack boolean not null,   -- total > 2000
  created_at             timestamptz not null default now(),
  expires_at             timestamptz not null,
  used_at                timestamptz
);
create index order_previews_user_idx on order_previews(user_id);

-- ---------- orders ----------
create table orders (
  id                uuid primary key default gen_random_uuid(),
  user_id           uuid not null references users(id) on delete cascade,
  restaurant_id     text not null references restaurants(id),
  confirmation_id   uuid not null unique references order_previews(id),  -- one order per preview (idempotency)
  status            order_status not null default 'PLACED',
  subtotal          integer not null,
  delivery_fee      integer not null,
  total             integer not null,
  eta_minutes       integer not null,
  -- address is SNAPSHOTTED from the user's profile by the server, never taken from tool/LLM input
  delivery_address  text not null,
  delivery_lat      double precision,
  delivery_lng      double precision,
  placed_at         timestamptz not null default now(),
  updated_at        timestamptz not null default now(),
  cancelled_at      timestamptz
);
create index orders_user_placed_idx on orders(user_id, placed_at desc);

create table order_items (
  order_id    uuid not null references orders(id) on delete cascade,
  dish_id     text not null references dishes(id),
  dish_name   text not null,      -- snapshot
  unit_price  integer not null,   -- snapshot
  quantity    integer not null check (quantity > 0),
  primary key (order_id, dish_id)
);

-- status timeline (used by track_order and live tracking)
create table order_events (
  id        bigserial primary key,
  order_id  uuid not null references orders(id) on delete cascade,
  status    order_status not null,
  at        timestamptz not null default now()
);
create index order_events_order_idx on order_events(order_id, at);

-- ---------- Genie chat + observability ----------
create table conversations (
  id          uuid primary key default gen_random_uuid(),
  user_id     uuid not null references users(id) on delete cascade,
  created_at  timestamptz not null default now()
);

create table messages (
  id               bigserial primary key,
  conversation_id  uuid not null references conversations(id) on delete cascade,
  role             text not null check (role in ('user', 'assistant', 'tool')),
  content          jsonb not null,
  created_at       timestamptz not null default now()
);
create index messages_conv_idx on messages(conversation_id, id);

-- every MCP tool call, from any client: powers the tool trace, evals and debugging
create table tool_calls (
  id           bigserial primary key,
  user_id      uuid references users(id) on delete cascade,
  tool         text not null,
  args         jsonb not null,
  ok           boolean not null,
  error_code   text,
  latency_ms   integer not null,
  created_at   timestamptz not null default now()
);
create index tool_calls_user_idx on tool_calls(user_id, created_at desc);

-- ---------- lock down Supabase's public REST API ----------
-- Our backend connects as the table owner (bypasses RLS). Enabling RLS with no policies
-- means the anon/authenticated keys exposed by Supabase can read NOTHING.
alter table users            enable row level security;
alter table user_profiles    enable row level security;
alter table api_tokens       enable row level security;
alter table restaurants      enable row level security;
alter table dishes           enable row level security;
alter table carts            enable row level security;
alter table cart_items       enable row level security;
alter table order_previews   enable row level security;
alter table orders           enable row level security;
alter table order_items      enable row level security;
alter table order_events     enable row level security;
alter table conversations    enable row level security;
alter table messages         enable row level security;
alter table tool_calls       enable row level security;
