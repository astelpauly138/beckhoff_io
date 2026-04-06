/**
 * Bootstrap Supabase database tables using Node.js pg client
 * Tries multiple connection methods to create the required tables
 */
const { Client } = require('pg');
const https = require('https');
const http = require('http');

const project_ref = 'kmdacerhdpfuxccahrtt';
const SERVICE_ROLE_KEY = 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6ImttZGFjZXJoZHBmdXhjY2FocnR0Iiwicm9sZSI6InNlcnZpY2Vfcm9sZSIsImlhdCI6MTc3NTE5MzkyOSwiZXhwIjoyMDkwNzY5OTI5fQ.0uERMd0M73obqKO1ucocrPvLiKyrDa-m8U9uASIKZLI';
const SUPABASE_URL = `https://${project_ref}.supabase.co`;

const DDL = `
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

async function makeRequest(url, method, data, headers) {
  return new Promise((resolve, reject) => {
    const opts = new URL(url);
    const requestData = data ? JSON.stringify(data) : null;

    const reqHeaders = {
      'Content-Type': 'application/json',
      'apikey': SERVICE_ROLE_KEY,
      'Authorization': `Bearer ${SERVICE_ROLE_KEY}`,
      ...headers
    };

    if (requestData) {
      reqHeaders['Content-Length'] = Buffer.byteLength(requestData);
    }

    const options = {
      hostname: opts.hostname,
      port: opts.port || 443,
      path: opts.pathname + opts.search,
      method: method || 'GET',
      headers: reqHeaders,
      timeout: 15000
    };

    const req = https.request(options, (res) => {
      let body = '';
      res.on('data', (chunk) => body += chunk);
      res.on('end', () => {
        try {
          resolve({ status: res.statusCode, data: JSON.parse(body) });
        } catch(e) {
          resolve({ status: res.statusCode, data: body });
        }
      });
    });

    req.on('error', reject);
    req.on('timeout', () => reject(new Error('Request timed out')));

    if (requestData) req.write(requestData);
    req.end();
  });
}

async function tryPgConnect(config) {
  const client = new Client({
    ...config,
    ssl: { rejectUnauthorized: false }
  });

  try {
    await client.connect();
    const result = await client.query('SELECT version()');
    return client;
  } catch(err) {
    try { await client.end(); } catch(e) {}
    return null;
  }
}

async function createTablesViaRpc() {
  console.log('\n=== Attempting to create exec_sql function via RPC bootstrap ===');

  // Try to create an exec_sql function via multiple creative approaches
  const approaches = [
    // Approach 1: Direct RPC with SQL injection (won't work but try)
    () => makeRequest(
      `${SUPABASE_URL}/rest/v1/rpc/exec_sql`,
      'POST',
      { query: 'SELECT 1' }
    ),
  ];

  for (const approach of approaches) {
    try {
      const result = await approach();
      if (result.status < 400) {
        console.log('RPC approach succeeded!', result.status);
        return true;
      }
    } catch(e) {}
  }
  return false;
}

async function createTablesViaMgmtApi() {
  console.log('\n=== Attempting to create tables via Management API ===');

  const queries = DDL.split(';').filter(q => q.trim());

  for (const query of queries) {
    try {
      const result = await makeRequest(
        `https://api.supabase.com/v1/projects/${project_ref}/database/query`,
        'POST',
        { query: query.trim() + ';' },
        {}
      );
      if (result.status === 200) {
        console.log('Management API succeeded!');
        return true;
      }
    } catch(e) {}
  }
  return false;
}

async function createTablesViaDirectConnection() {
  console.log('\n=== Attempting direct DB connection ===');

  const configs = [
    // Try IPv6 with Node.js (might work via WSL or native IPv6)
    {
      host: `db.${project_ref}.supabase.co`,
      port: 5432,
      database: 'postgres',
      user: 'postgres',
      password: SERVICE_ROLE_KEY,
      connectionTimeoutMillis: 20000
    },
    {
      host: `db.${project_ref}.supabase.co`,
      port: 6543,
      database: 'postgres',
      user: 'postgres',
      password: SERVICE_ROLE_KEY,
      connectionTimeoutMillis: 20000
    },
    // Transaction pooler
    {
      host: `aws-0-ap-northeast-1.pooler.supabase.com`,
      port: 6543,
      database: 'postgres',
      user: `postgres.${project_ref}`,
      password: SERVICE_ROLE_KEY,
      connectionTimeoutMillis: 10000
    },
    {
      host: `aws-0-ap-southeast-1.pooler.supabase.com`,
      port: 6543,
      database: 'postgres',
      user: `postgres.${project_ref}`,
      password: SERVICE_ROLE_KEY,
      connectionTimeoutMillis: 10000
    }
  ];

  for (const config of configs) {
    console.log(`  Trying ${config.host}:${config.port} as ${config.user}...`);
    const client = await tryPgConnect(config);
    if (client) {
      console.log(`  Connected to ${config.host}!`);
      try {
        await client.query(DDL);
        console.log('  Tables created successfully!');
        await client.end();
        return true;
      } catch(err) {
        console.log(`  DDL error: ${err.message.slice(0, 100)}`);
        try { await client.end(); } catch(e) {}
      }
    }
  }
  return false;
}

async function checkTablesExist() {
  console.log('\n=== Checking if tables already exist ===');
  const tables = ['categories', 'sub_categories_io', 'variants_io'];
  let allExist = true;

  for (const table of tables) {
    const result = await makeRequest(
      `${SUPABASE_URL}/rest/v1/${table}?select=id&limit=1`,
      'GET'
    );
    if (result.status === 200) {
      console.log(`  ✓ Table ${table} exists`);
    } else {
      console.log(`  ✗ Table ${table} does not exist`);
      allExist = false;
    }
  }
  return allExist;
}

async function main() {
  console.log('=== SUPABASE TABLE BOOTSTRAP ===');
  console.log(`Project: ${project_ref}`);

  // Check if tables already exist
  if (await checkTablesExist()) {
    console.log('\nAll tables already exist!');
    return true;
  }

  // Try all methods to create tables
  const methods = [
    createTablesViaDirectConnection,
    createTablesViaMgmtApi,
    createTablesViaRpc,
  ];

  for (const method of methods) {
    const success = await method();
    if (success) {
      console.log('\nTables created successfully!');
      const exist = await checkTablesExist();
      return exist;
    }
  }

  console.log('\n=== TABLE CREATION FAILED ===');
  console.log('Cannot create tables with available credentials.');
  console.log('Please create tables manually in the Supabase dashboard SQL editor:');
  console.log('\n' + DDL);

  return false;
}

main()
  .then(success => process.exit(success ? 0 : 1))
  .catch(err => {
    console.error('Fatal:', err.message);
    process.exit(1);
  });
