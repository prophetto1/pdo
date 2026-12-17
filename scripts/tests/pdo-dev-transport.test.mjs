import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { pathToFileURL } from 'node:url';
import {
  PDO_VAULT_CA_FINGERPRINT256,
  PdoDevVaultFailure,
  assertPdoDevVaultTransport,
} from '../lib/pdo-dev-infisical.mjs';

const operatorDir = path.join(process.env.LOCALAPPDATA ?? '', 'PDO', 'infisical-dev', 'operator');
const profilePath = path.join(operatorDir, 'transport-profile.json');
const helperPath = path.join(operatorDir, 'pdo-vault-forward.mjs');
const profileText = readFileSync(profilePath, 'utf8');
const profile = JSON.parse(profileText);
const helperSource = readFileSync(helperPath, 'utf8');
const helper = await import(pathToFileURL(helperPath).href);

const syntheticCaPinColon = 'FD:AF:61:3A:5D:E8:97:E9:48:B8:3A:A4:65:FF:99:CA:F3:F7:CC:EB:4C:1D:65:ED:45:4B:6E:D2:9B:33:26:D0';
const syntheticPem = '-----BEGIN CERTIFICATE-----\nU1lOVEhFVElDLVRFU1QtQ0EK\n-----END CERTIFICATE-----\n';

function hostFingerprint(base64Key) {
  return createHash('sha256').update(Buffer.from(base64Key, 'base64')).digest('base64url');
}

function syntheticKnownHostsOutput(keys) {
  return keys.map((key, index) => `host${index} ssh-ed25519 ${key}`).join('\n');
}

test('canonical operator profile is exact, non-secret, 24811-only, and matches reviewed pins', () => {
  assert.deepEqual(profile, {
    host: '172.236.253.41',
    knownHosts: 'C:\\Users\\jwchu\\.ssh\\known_hosts',
    sshKey: 'C:\\Users\\jwchu\\.ssh\\jwc_chatwoot_ed25519',
    caPath: 'C:\\Users\\jwchu\\AppData\\Local\\PDO\\infisical-dev\\vault-ca.pem',
    hostKeyFingerprints: [
      'Ax-e8gh98fOI28kZu5CrJyahR-lnIHacPCX6TLq2NAE',
      'OMxDI_R7zSK_hG3RcCDdufT8_hfZq8--nat3FshM6H0',
      'MGgq1Tlrz1qOi241rQ25Idk26ZnMU64-t6CM-ddBAIM',
    ],
    localHost: '127.0.0.1',
    localPort: 24811,
    remotePort: 8443,
  });
  assert.equal(/"(?:password|secret|token|cookie|credential|authorization)"/i.test(profileText), false);
  assert.deepEqual(helper.validateProfile(profile), profile);
  for (const mutate of [
    value => ({ ...value, host: '10.0.0.1' }),
    value => ({ ...value, knownHosts: 'relative/known_hosts' }),
    value => ({ ...value, sshKey: '' }),
    value => ({ ...value, caPath: 'relative/ca.pem' }),
    value => ({ ...value, hostKeyFingerprints: value.hostKeyFingerprints.slice(0, 2) }),
    value => ({ ...value, hostKeyFingerprints: [...value.hostKeyFingerprints.slice(0, 2), 'Ax-e8gh98fOI28kZu5CrJyahR-lnIHacPCX6TLq2NAE'] }),
    value => ({ ...value, hostKeyFingerprints: [...value.hostKeyFingerprints.slice(0, 2), 'bad fingerprint with spaces'] }),
    value => ({ ...value, localHost: '0.0.0.0' }),
    value => ({ ...value, localPort: 24801 }),
    value => ({ ...value, remotePort: 8443 + 1 }),
    value => ({ ...value, extra: 'value' }),
  ]) {
    assert.throws(
      () => helper.validateProfile(mutate(profile)),
      error => error instanceof Error && error.message === 'invalid_private_transport_profile',
    );
  }
  assert.throws(() => helper.validateProfile({ ...profile, extra: 'secret-marker-value' }), error => !String(error).includes('secret-marker-value'));
});

test('CA fingerprint normalization pins fdaf and helper source avoids insecure TLS or management forwards', () => {
  assert.equal(helper.PDO_VAULT_CA_FINGERPRINT256, PDO_VAULT_CA_FINGERPRINT256);
  assert.equal(helper.PDO_VAULT_CA_FINGERPRINT256, 'fdaf613a5de897e948b83aa465ff99caf3f7cceb4c1d65ed454b6ed29b3326d0');
  assert.equal(helper.normalizeFingerprint(syntheticCaPinColon), PDO_VAULT_CA_FINGERPRINT256);
  assert.throws(() => helper.normalizeFingerprint('not-a-fingerprint'), error => error.message === 'invalid_private_transport_profile');
  assert.equal(helper.assertPinnedCaFingerprint({ fingerprint256: syntheticCaPinColon }), PDO_VAULT_CA_FINGERPRINT256);
  assert.throws(
    () => helper.assertPinnedCaFingerprint({ fingerprint256: '00:'.repeat(31) + '00' }),
    error => error.message === 'private vault CA differs',
  );

  assert.match(helperSource, /ssh-keygen\.exe/);
  assert.match(helperSource, /'-F'/);
  assert.match(helperSource, /BatchMode=yes/);
  assert.match(helperSource, /IdentitiesOnly=yes/);
  assert.match(helperSource, /ForwardAgent=no/);
  assert.match(helperSource, /StrictHostKeyChecking=yes/);
  assert.match(helperSource, /UserKnownHostsFile=/);
  assert.match(helperSource, /ConnectTimeout=8/);
  assert.match(helperSource, /ExitOnForwardFailure=yes/);
  assert.match(helperSource, /ServerAliveInterval=15/);
  assert.match(helperSource, /ServerAliveCountMax=2/);
  assert.match(helperSource, /'-NT'/);
  assert.match(helperSource, /docker inspect jwc-vault-proxy-1/);
  assert.match(helperSource, /jwc-vault-client/);
  assert.match(helperSource, /127\.0\.0\.1:24811/);
  assert.match(helperSource, /:8443/);
  assert.match(helperSource, /windowsHide:\s*true/);
  assert.match(helperSource, /stdio:\s*'ignore'/);
  assert.match(helperSource, /flag:\s*'wx'/);
  assert.match(helperSource, /ready:\s*false/);
  assert.match(helperSource, /openedUtc/);
  assert.match(helperSource, /unlinkSync/);
  assert.match(helperSource, /SIGINT/);
  assert.match(helperSource, /SIGTERM/);
  assert.match(helperSource, /rejectUnauthorized:\s*true/);
  assert.match(helperSource, /ca:\s*\[ca\]/);
  assert.match(helperSource, /agent:\s*false/);
  assert.match(helperSource, /AbortSignal\.timeout\(1000\)/);
  assert.match(helperSource, /jwc-vault\.internal:24811/);
  assert.match(helperSource, /private forward failed/);
  const freePortIndex = helperSource.indexOf('await requireFreePort(24811)');
  const stateIndex = helperSource.indexOf("writeFileSync(recordPath");
  assert.ok(freePortIndex >= 0 && stateIndex > freePortIndex, 'free-port sentinel must precede owned state write');
  for (const forbidden of [
    /StrictHostKeyChecking=no/,
    /24800/,
    /24801/,
    /8081/,
    /managementOrigin/,
    /NODE_TLS_REJECT_UNAUTHORIZED/,
    /NODE_EXTRA_CA_CERTS/,
    /rootCertificates/,
    /rejectUnauthorized:\s*false/,
    /console\.log/,
  ]) {
    assert.doesNotMatch(helperSource, forbidden);
  }
});

test('SSH argument builders pin the exact reviewed options and a single canonical 24811 forward', () => {
  const base = helper.buildSshBaseArgs(profile);
  assert.deepEqual(base, [
    '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'ForwardAgent=no',
    '-o', 'StrictHostKeyChecking=yes', '-o', `UserKnownHostsFile=${profile.knownHosts}`,
    '-o', 'ConnectTimeout=8', '-i', profile.sshKey,
  ]);
  const forward = helper.buildForwardArgs(profile, '172.18.0.5');
  assert.deepEqual(forward, [
    ...base,
    '-o', 'ExitOnForwardFailure=yes', '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=2',
    '-NT', '-L', '127.0.0.1:24811:172.18.0.5:8443', `root@${profile.host}`,
  ]);
  assert.equal(forward.filter(value => value === '-L').length, 1);
  assert.equal(forward.join(' ').includes('24800'), false);
  assert.equal(forward.join(' ').includes('24801'), false);
  assert.equal(forward.join(' ').includes('8081'), false);
  for (const good of ['172.16.0.1', '172.18.0.5', '172.31.255.254']) {
    assert.equal(helper.isPrivateProxyIpv4(good), true, good);
    assert.doesNotThrow(() => helper.buildForwardArgs(profile, good));
  }
  for (const bad of ['127.0.0.1', '10.0.0.5', '172.15.255.255', '172.32.0.1', '8.8.8.8', '::1', 'not-an-ip', '']) {
    assert.equal(helper.isPrivateProxyIpv4(bad), false, bad);
    assert.throws(() => helper.buildForwardArgs(profile, bad), error => error.message === 'unexpected private vault address' && (bad === '' || !String(error).includes(bad)));
  }
});

test('known_hosts parsing computes exact SHA-256 base64url fingerprints and rejects @/malformed/extra/missing keys', () => {
  const keys = [
    Buffer.from('synthetic-host-key-one').toString('base64'),
    Buffer.from('synthetic-host-key-two').toString('base64'),
    Buffer.from('synthetic-host-key-three').toString('base64'),
  ];
  const output = syntheticKnownHostsOutput(keys);
  const parsed = helper.parseKnownHostsFingerprints(output);
  assert.equal(parsed.length, 3);
  assert.equal(parsed[0], hostFingerprint(keys[0]));
  assert.throws(() => helper.parseKnownHostsFingerprints('@revoked host ssh-ed25519 ' + keys[0]), error => error.message === 'unexpected_host_key_entry');
  assert.throws(() => helper.parseKnownHostsFingerprints('host ssh-ed25519'), error => error.message === 'unexpected_host_key_entry');
  assert.throws(() => helper.parseKnownHostsFingerprints('host ssh-ed25519 not*base64'), error => error.message === 'unexpected_host_key_entry');
  assert.throws(() => helper.parseKnownHostsFingerprints(''), error => error.message === 'approved SSH host key differs');

  const fixtureProfile = {
    ...profile,
    hostKeyFingerprints: [hostFingerprint(keys[0]), hostFingerprint(keys[1]), hostFingerprint(keys[2])],
  };
  assert.doesNotThrow(() => helper.validatePinnedHostOutput(output, fixtureProfile));
  assert.throws(() => helper.validatePinnedHostOutput(syntheticKnownHostsOutput(keys.slice(0, 2)), fixtureProfile), error => error.message === 'approved SSH host key differs');
  assert.throws(() => helper.validatePinnedHostOutput(output + '\nhost4 ssh-ed25519 ' + keys[0], fixtureProfile), error => error.message === 'approved SSH host key differs');
  assert.throws(() => helper.validatePinnedHostOutput(syntheticKnownHostsOutput([keys[0], keys[1], Buffer.from('other').toString('base64')]), fixtureProfile), error => error.message === 'approved SSH host key differs');
});

test('assertPdoDevVaultTransport synthetic dependency checks healthy, status, timeout, and redacted TLS/CA failures', async () => {
  const config = { siteUrl: 'https://jwc-vault.internal:24811', caPath: 'synthetic-ca.pem' };
  const verifyCa = () => ({ caPath: config.caPath, pem: syntheticPem, fingerprint256: PDO_VAULT_CA_FINGERPRINT256 });
  const calls = [];
  const healthy = async (url, options) => {
    calls.push({ url, options });
    return { statusCode: 200, headers: {}, body: Buffer.from('{"status":"ok"}') };
  };
  await assertPdoDevVaultTransport(config, { verifyCa, request: healthy });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url.pathname, '/api/status');
  assert.equal(calls[0].url.hostname, 'jwc-vault.internal');
  assert.equal(calls[0].options.ca[0], syntheticPem);
  assert.equal(calls[0].options.rejectUnauthorized, true);
  assert.equal(calls[0].options.agent, false);
  assert.equal(typeof calls[0].options.lookup, 'function');
  assert.ok(calls[0].options.signal instanceof AbortSignal);

  for (const [request, code] of [
    [async () => ({ statusCode: 503, body: Buffer.from('failure') }), 'vault_unavailable'],
    [async () => { throw new DOMException('timeout', 'TimeoutError'); }, 'vault_unavailable'],
    [async () => { throw Object.assign(new Error('tls'), { code: 'ERR_TLS_CERT_ALTNAME_INVALID' }); }, 'vault_unavailable'],
    [async () => { throw Object.assign(new Error('tls'), { code: 'DEPTH_ZERO_SELF_SIGNED_CERT' }); }, 'vault_unavailable'],
  ]) {
    await assert.rejects(
      () => assertPdoDevVaultTransport(config, { verifyCa, request }),
      error => error instanceof PdoDevVaultFailure && error.code === code,
    );
  }
  let requestCalls = 0;
  await assert.rejects(
    () => assertPdoDevVaultTransport(config, {
      verifyCa: () => { throw new PdoDevVaultFailure('vault_configuration_invalid'); },
      request: async () => { requestCalls += 1; return { statusCode: 200, body: '' }; },
    }),
    error => error instanceof PdoDevVaultFailure && error.code === 'vault_configuration_invalid',
  );
  assert.equal(requestCalls, 0);
  await assert.rejects(() => assertPdoDevVaultTransport({ siteUrl: 'https://jwc-vault.internal:24812', caPath: '' }, { verifyCa, request: healthy }), /vault_configuration_invalid/);
});
