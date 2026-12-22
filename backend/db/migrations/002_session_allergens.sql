-- 002: allergens declared during a session ("no soy today"), on top of the profile's.
-- They live on the cart and only grow until the cart is cleared or an order is placed.
-- Idempotent: safe to run more than once.
alter table carts add column if not exists session_allergens text[] not null default '{}';
