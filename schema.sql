CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS wines (
    slug text PRIMARY KEY,
    source_url text UNIQUE NOT NULL,
    name text NOT NULL,
    winery text NOT NULL,
    region text NOT NULL,
    grape_varieties text[] NOT NULL,
    color text NOT NULL,
    sweetness text NOT NULL,
    alcohol_min numeric,
    alcohol_max numeric,
    serving_temp_min smallint,
    serving_temp_max smallint,
    food_pairings text[] NOT NULL,
    user_rating numeric CHECK (user_rating BETWEEN 0 AND 5),
    guide_rating numeric CHECK (guide_rating BETWEEN 0 AND 5),
    image_url text,
    description text,
    taste_profile jsonb,
    embedding vector,
    active boolean NOT NULL DEFAULT true,
    CHECK (alcohol_min >= 0 AND alcohol_max <= 100 AND alcohol_min <= alcohol_max),
    CHECK (serving_temp_min <= serving_temp_max)
);
CREATE INDEX IF NOT EXISTS wines_style ON wines(color, sweetness);
CREATE INDEX IF NOT EXISTS wines_grapes ON wines USING gin(grape_varieties);
CREATE INDEX IF NOT EXISTS wines_food ON wines USING gin(food_pairings);

CREATE TABLE IF NOT EXISTS grape_profiles (
    name text PRIMARY KEY,
    profile jsonb,
    source_url text,
    CHECK (profile IS NULL OR source_url IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS wine_offers (
    wine_slug text PRIMARY KEY REFERENCES wines(slug),
    price numeric(12,2) CHECK (price > 0),
    stock_quantity integer CHECK (stock_quantity >= 0),
    in_stock boolean GENERATED ALWAYS AS (stock_quantity > 0) STORED,
    source text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (price IS NOT NULL OR stock_quantity IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS users (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    taste_profile jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS conversations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title text NOT NULL DEFAULT 'Новый диалог',
    context jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS conversations_owner ON conversations(user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversation_id uuid NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role text NOT NULL CHECK (role IN ('user','assistant')),
    content text NOT NULL,
    recommendations jsonb NOT NULL DEFAULT '[]',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_chat ON messages(conversation_id, id);

CREATE TABLE IF NOT EXISTS feedback (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    wine_slug text REFERENCES wines(slug),
    action text NOT NULL CHECK (action IN ('view','like','dislike','preference')),
    reason text,
    recipient text NOT NULL CHECK (recipient IN ('self','gift','group','other')),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (wine_slug IS NOT NULL OR action = 'preference')
);
CREATE INDEX IF NOT EXISTS feedback_owner ON feedback(user_id, recipient, created_at DESC);

CREATE TABLE IF NOT EXISTS favorites (
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    wine_slug text NOT NULL REFERENCES wines(slug),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, wine_slug)
);
