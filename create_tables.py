"""
Create Supabase tables using the Supabase Management API
"""
import requests
import json

SUPABASE_URL = "https://kmdacerhdpfuxccahrtt.supabase.co"
SERVICE_ROLE_KEY = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6ImttZGFjZXJoZHBmdXhjY2FocnR0Iiwicm9sZSI6InNlcnZpY2Vfcm9sZSIsImlhdCI6MTc3NTE5MzkyOSwiZXhwIjoyMDkwNzY5OTI5fQ.0uERMd0M73obqKO1ucocrPvLiKyrDa-m8U9uASIKZLI"
project_ref = "kmdacerhdpfuxccahrtt"

# The Supabase Management API requires a Personal Access Token
# But we can create tables using the Supabase "database migrations" API
# OR: use the REST API to create the exec_sql helper function

# Method: Use Supabase's internal API that accepts SQL via the service role
# This is the /rest/v1/rpc endpoint but we need to bootstrap it

# Try the Supabase admin SQL endpoint (v2 API)
headers = {
    "apikey": SERVICE_ROLE_KEY,
    "Authorization": f"Bearer {SERVICE_ROLE_KEY}",
    "Content-Type": "application/json"
}

# Use the correct Supabase SQL API endpoint
# Supabase exposes SQL via: POST https://{ref}.supabase.co/rest/v1/rpc/exec
# But this requires the function to exist.

# The workaround: use the Supabase "migrations" or "schema" endpoints
# For a fresh project, we can use the Supabase CLI approach via HTTP

# ACTUAL WORKING SOLUTION:
# Supabase's PostgREST exposes the pg_catalog schema for superusers
# Use the introspection endpoint to find existing functions

# Try: Use supabase-py's direct postgres connection
# The connection string is available from the Supabase dashboard
# Format: postgresql://postgres:[PASSWORD]@db.[REF].supabase.co:5432/postgres

# Since we don't have the DB password, we'll use the REST API bootstrap approach:
# 1. Use the Supabase Edge Functions or Database Webhooks to run SQL
# OR
# 2. Bootstrap by creating the exec_sql function via a raw POST

# The KEY insight: PostgREST allows calling stored procedures.
# We can POST to /rest/v1/rpc/{function_name}
# If we create the exec_sql function, we can then use it.

# BUT: To create the function, we need DDL access.

# FINAL APPROACH: Use the Supabase platform SQL endpoint
# https://supabase.com/docs/reference/api/introduction
# POST https://api.supabase.com/v1/projects/{project_ref}/database/query

# This requires an access token (PAT). Let's try with the service role key anyway.
sql_queries = [
    """
    CREATE TABLE IF NOT EXISTS public.categories (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        name TEXT NOT NULL,
        url TEXT,
        description TEXT,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS public.sub_categories_io (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        category_id UUID REFERENCES public.categories(id),
        name TEXT NOT NULL,
        url TEXT,
        description TEXT,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS public.sub_sections_io (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        sub_category_id UUID REFERENCES public.sub_categories_io(id),
        name TEXT,
        url TEXT,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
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
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS public.variant_technical_data_io (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        variant_id UUID REFERENCES public.variants_io(id),
        spec_key TEXT NOT NULL,
        spec_value TEXT,
        spec_unit TEXT,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS public.raw_scraped_json (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        url TEXT NOT NULL,
        raw_data JSONB,
        scraped_at TIMESTAMPTZ DEFAULT NOW()
    )
    """
]

print("Attempting to create tables via Supabase Management API...")

for i, sql in enumerate(sql_queries):
    table_name = sql.strip().split("public.")[1].split("(")[0].strip() if "public." in sql else f"table_{i}"

    # Try Management API v1
    r = requests.post(
        f"https://api.supabase.com/v1/projects/{project_ref}/database/query",
        headers={
            "Authorization": f"Bearer {SERVICE_ROLE_KEY}",
            "Content-Type": "application/json"
        },
        json={"query": sql.strip()},
        timeout=15
    )
    print(f"  [{table_name}] Management API: {r.status_code} - {r.text[:100]}")

    if r.status_code == 200:
        print(f"  SUCCESS!")
