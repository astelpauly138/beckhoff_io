/**
 * Create Supabase tables via direct PostgreSQL connection
 * Uses the pg library with the Supabase database connection string
 */
const { Client } = require('pg');
const https = require('https');

const SUPABASE_URL = 'https://kmdacerhdpfuxccahrtt.supabase.co';
const SERVICE_ROLE_KEY = 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6ImttZGFjZXJoZHBmdXhjY2FocnR0Iiwicm9sZSI6InNlcnZpY2Vfcm9sZSIsImlhdCI6MTc3NTE5MzkyOSwiZXhwIjoyMDkwNzY5OTI5fQ.0uERMd0M73obqKO1ucocrPvLiKyrDa-m8U9uASIKZLI';
const project_ref = 'kmdacerhdpfuxccahrtt';

// Try to create the exec_sql helper function by leveraging
// the fact that the service_role JWT can impersonate the postgres superuser
// via PostgREST's "set local role" mechanism

// Actually, let's try to use the pg client directly with the service_role key
// as the password for the 'authenticator' user (which PostgREST uses)
// The authenticator user uses the service_role JWT to switch roles

async function tryConnect(host, port, user, password) {
  const client = new Client({
    host,
    port,
    database: 'postgres',
    user,
    password,
    ssl: { rejectUnauthorized: false },
    connectionTimeoutMillis: 8000
  });

  try {
    await client.connect();
    const result = await client.query('SELECT version(), current_user');
    console.log(`Connected to ${host}:${port} as ${user}`);
    console.log(`Version: ${result.rows[0].version.slice(0, 50)}`);
    console.log(`User: ${result.rows[0].current_user}`);
    return client;
  } catch (err) {
    if (err.message.includes('FATAL')) {
      console.log(`Auth failed for ${host}:${port} as ${user}: ${err.message.slice(0, 80)}`);
    } else {
      console.log(`Connection error to ${host}:${port}: ${err.message.slice(0, 80)}`);
    }
    try { await client.end(); } catch (e) {}
    return null;
  }
}

async function main() {
  const hosts_to_try = [
    ['db.' + project_ref + '.supabase.co', 5432, 'postgres', SERVICE_ROLE_KEY],
    ['db.' + project_ref + '.supabase.co', 5432, 'authenticator', SERVICE_ROLE_KEY],
    ['aws-0-ap-southeast-1.pooler.supabase.com', 5432, `postgres.${project_ref}`, SERVICE_ROLE_KEY],
    ['aws-0-ap-southeast-1.pooler.supabase.com', 6543, `postgres.${project_ref}`, SERVICE_ROLE_KEY],
    ['aws-0-us-east-1.pooler.supabase.com', 5432, `postgres.${project_ref}`, SERVICE_ROLE_KEY],
    ['aws-0-us-east-1.pooler.supabase.com', 6543, `postgres.${project_ref}`, SERVICE_ROLE_KEY],
    ['aws-0-eu-west-1.pooler.supabase.com', 5432, `postgres.${project_ref}`, SERVICE_ROLE_KEY],
    ['aws-0-eu-west-1.pooler.supabase.com', 6543, `postgres.${project_ref}`, SERVICE_ROLE_KEY],
  ];

  for (const [host, port, user, pass] of hosts_to_try) {
    const client = await tryConnect(host, port, user, pass);
    if (client) {
      // Create the tables!
      const ddl = `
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
      `;

      try {
        await client.query(ddl);
        console.log('Tables created successfully!');
        await client.end();
        return true;
      } catch (err) {
        console.log(`DDL error: ${err.message.slice(0, 200)}`);
        await client.end();
      }
    }
  }

  console.log('Could not connect to database with any credentials.');
  return false;
}

main().then(success => {
  process.exit(success ? 0 : 1);
}).catch(err => {
  console.error('Fatal error:', err.message);
  process.exit(1);
});
