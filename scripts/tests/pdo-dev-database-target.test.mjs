import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import {
  PDO_DEV_DATABASE_NAME,
  PDO_DEV_DATABASE_ROLE,
  PDO_DEV_PROJECT_REF,
  PDO_DEV_SUPABASE_CA_FILE_SHA256,
  PDO_DEV_SUPABASE_CA_FINGERPRINT256,
  PDO_DEV_SUPABASE_CA_FINGERPRINT256_COLON,
  PDO_DEV_SUPABASE_CA_PATH,
  derivePdoDevVerifyFullUrl,
  normalizeX509Sha256,
  parsePdoDevDirectUrl,
  verifyPdoDevCa,
} from '../lib/pdo-dev-database-target.mjs';

const valid = 'postgresql://pdo_dev_app:***@db.sziabjtbrpduyuydcfog.supabase.co:5432/postgres?channel_binding=require&sslmode=require';
const supabasePin = '807025ad50d4ed219d2c9c7d299c004f824eb00cf7f65afef607d07b72e6cafa';
const syntheticBytes = Buffer.from('SYNTHETIC_TEST_CA_BYTES');
const syntheticFileSha256 = createHash('sha256').update(syntheticBytes).digest('hex');

class SyntheticCertificate {
  constructor() {
    this.fingerprint256 = PDO_DEV_SUPABASE_CA_FINGERPRINT256_COLON;
  }
}

function syntheticCaDeps(overrides = {}) {
  return {
    readFileSync: () => syntheticBytes,
    statSync: () => ({ isFile: () => true, size: syntheticBytes.length }),
    realpathSync: value => value,
    X509Certificate: SyntheticCertificate,
    expectedFileSha256: syntheticFileSha256,
    expectedFingerprint256: PDO_DEV_SUPABASE_CA_FINGERPRINT256,
    ...overrides,
  };
}

test('canonical constants and X.509 SHA-256 normalization match the pinned Dev target', () => {
  assert.equal(PDO_DEV_PROJECT_REF, 'sziabjtbrpduyuydcfog');
  assert.equal(PDO_DEV_DATABASE_ROLE, 'pdo_dev_app');
  assert.equal(PDO_DEV_DATABASE_NAME, '/postgres');
  assert.equal(PDO_DEV_SUPABASE_CA_FILE_SHA256, '1dcaafbf6fda7f21e34ff35825c1a1354408ea11e5839157e690af851c73453a');
  assert.equal(PDO_DEV_SUPABASE_CA_FINGERPRINT256, supabasePin);
  assert.equal(normalizeX509Sha256(PDO_DEV_SUPABASE_CA_FINGERPRINT256_COLON), supabasePin);
  assert.equal(normalizeX509Sha256('80:70:25:ad:50:d4:ed:21:9d:2c:9c:7d:29:9c:00:4f:82:4e:b0:0c:f7:f6:5a:fe:f6:07:d0:7b:72:e6:ca:fa'), supabasePin);
  assert.equal(normalizeX509Sha256('  ' + supabasePin.toUpperCase() + '  '), supabasePin);
  for (const bad of ['', 'abc', '80:70:25', 'z'.repeat(64), supabasePin + '0', supabasePin.slice(1)]) {
    assert.throws(() => normalizeX509Sha256(bad), /dev_database_ca_invalid/);
  }
  assert.throws(() => normalizeX509Sha256(null), /dev_database_ca_invalid/);
});

test('verifies only the pinned Supabase Dev CA bytes and allows an exact test-owned temp path', () => {
  const ca = verifyPdoDevCa(PDO_DEV_SUPABASE_CA_PATH, syntheticCaDeps());
  assert.equal(ca.caPath, path.resolve(PDO_DEV_SUPABASE_CA_PATH));
  assert.equal(ca.fileSha256, syntheticFileSha256);
  assert.equal(ca.fingerprint256, supabasePin);

  const tempCopy = path.join(os.tmpdir(), 'pdo-dev-ca-synthetic-copy.crt');
  assert.equal(verifyPdoDevCa(tempCopy, syntheticCaDeps()).fileSha256, syntheticFileSha256);
  assert.throws(
    () => verifyPdoDevCa(tempCopy, syntheticCaDeps({ readFileSync: () => Buffer.from('tampered') })),
    /dev_database_ca_invalid/,
  );
  assert.throws(() => verifyPdoDevCa('', syntheticCaDeps()), /dev_database_ca_invalid/);
  assert.throws(() => verifyPdoDevCa('C:/Windows/system-root-not-allowed.pem', syntheticCaDeps()), /dev_database_ca_invalid/);
  assert.throws(
    () => verifyPdoDevCa(PDO_DEV_SUPABASE_CA_PATH, syntheticCaDeps({ statSync: () => ({ isFile: () => false, size: 0 }) })),
    /dev_database_ca_invalid/,
  );
  assert.throws(
    () => verifyPdoDevCa(PDO_DEV_SUPABASE_CA_PATH, syntheticCaDeps({ readFileSync: () => { throw new Error('missing'); } })),
    /dev_database_ca_invalid/,
  );
});

test('rejects a certificate fingerprint mismatch after file hash passes', () => {
  class WrongFingerprintCertificate {
    constructor() {
      this.fingerprint256 = '00:'.repeat(31) + '00';
    }
  }
  assert.throws(
    () => verifyPdoDevCa(PDO_DEV_SUPABASE_CA_PATH, syntheticCaDeps({ X509Certificate: WrongFingerprintCertificate })),
    /dev_database_ca_invalid/,
  );
  assert.throws(
    () => verifyPdoDevCa(PDO_DEV_SUPABASE_CA_PATH, syntheticCaDeps({ expectedFingerprint256: 'not-a-fingerprint' })),
    /dev_database_ca_invalid/,
  );
});

test('parses canonical direct URLs, decodes passwords, and keeps secrets non-enumerable', () => {
  const parsed = parsePdoDevDirectUrl(valid);
  assert.equal(parsed.directUrl, valid);
  assert.equal(parsed.username, 'pdo_dev_app');
  assert.equal(parsed.password, '***');
  assert.equal(parsed.hostname, 'db.sziabjtbrpduyuydcfog.supabase.co');
  assert.equal(parsed.port, '5432');
  assert.equal(parsed.database, '/postgres');
  assert.deepEqual(Object.keys(parsed).sort(), ['database', 'hostname', 'port', 'username']);
  assert.equal(JSON.stringify(parsed).includes('***'), false);

  const encoded = parsePdoDevDirectUrl(valid.replace('***', 'p%40ss%3Aword%2F%E2%9C%93'));
  assert.equal(encoded.password, 'p@ss:word/✓');
  const derived = derivePdoDevVerifyFullUrl(encoded, PDO_DEV_SUPABASE_CA_PATH, syntheticCaDeps());
  const derivedUrl = new URL(derived.url);
  assert.equal(decodeURIComponent(derivedUrl.password), 'p@ss:word/✓');
  assert.equal(derivedUrl.username, 'pdo_dev_app.sziabjtbrpduyuydcfog');
  assert.equal(derivedUrl.hostname, 'aws-1-ca-central-1.pooler.supabase.com');
  assert.equal(derivedUrl.port, '5432');
  assert.equal(derivedUrl.pathname, '/postgres');
  assert.equal(derivedUrl.searchParams.get('sslmode'), 'verify-full');
  assert.equal(derivedUrl.searchParams.get('sslrootcert'), path.resolve(PDO_DEV_SUPABASE_CA_PATH));
  assert.equal(derivedUrl.searchParams.get('channel_binding'), 'prefer');
  assert.deepEqual(derived.safe, {
    projectRef: PDO_DEV_PROJECT_REF,
    role: PDO_DEV_DATABASE_ROLE,
    database: '/postgres',
    poolerHost: 'aws-1-ca-central-1.pooler.supabase.com',
    tlsMode: 'verify-full',
  });
});

test('accepts reordered query keys but rejects every noncanonical production target', () => {
  assert.equal(parsePdoDevDirectUrl(valid).hostname, 'db.sziabjtbrpduyuydcfog.supabase.co');
  for (const bad of [
    valid.replace('pdo_dev_app', 'pdo_app'),
    valid.replace('sziabjtbrpduyuydcfog', 'gvwcldnpbkezugmolhsn'),
    valid.replace('channel_binding=require', 'channel_binding=prefer'),
    valid.replace('sslmode=require', 'sslmode=verify-full'),
    valid.replace('sslmode=require', 'sslmode=require&sslmode=require'),
    valid.replace('channel_binding=require', 'channel_binding=require&channel_binding=prefer'),
    valid + '&host=evil.invalid',
    valid.replace('postgres?', 'pdo_test?'),
    valid.replace(':5432', ':6543'),
    valid + '#fragment',
    valid.replace('postgresql://', 'postgres://'),
    valid.replace('postgresql://', 'http://'),
    valid.replace('***@', '@'),
    valid.trim() + ' ',
    '',
    'not a url',
  ]) {
    assert.throws(() => parsePdoDevDirectUrl(bad), /dev_database_target_invalid/, bad);
  }
  assert.throws(
    () => derivePdoDevVerifyFullUrl(parsePdoDevDirectUrl(valid), 'C:/Windows/system-root-not-allowed.pem', syntheticCaDeps()),
    /dev_database_ca_invalid/,
  );
  assert.throws(() => derivePdoDevVerifyFullUrl({}), /dev_database_target_invalid/);
});
