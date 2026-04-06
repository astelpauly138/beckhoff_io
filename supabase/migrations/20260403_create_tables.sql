-- Create beckhoff_io tables
CREATE TABLE IF NOT EXISTS public.categories (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL,
    url TEXT,
    description TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.sub_categories_io (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    category_id UUID REFERENCES public.categories(id),
    name TEXT NOT NULL,
    url TEXT,
    description TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.sub_sections_io (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    sub_category_id UUID REFERENCES public.sub_categories_io(id),
    name TEXT,
    url TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.variants_io (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    sub_category_id UUID REFERENCES public.sub_categories_io(id),
    sub_section_id UUID REFERENCES public.sub_sections_io(id),
    product_code TEXT UNIQUE NOT NULL,
    product_name TEXT NOT NULL,
    description TEXT,
    features JSONB,
    ordering_info JSONB,
    url TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.variant_technical_data_io (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    variant_id UUID REFERENCES public.variants_io(id),
    spec_key TEXT NOT NULL,
    spec_value TEXT,
    spec_unit TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.raw_scraped_json (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    url TEXT NOT NULL,
    raw_data JSONB,
    scraped_at TIMESTAMPTZ DEFAULT NOW()
);
