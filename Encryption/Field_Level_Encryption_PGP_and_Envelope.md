# Field-Level Encryption with PGP and Envelope Encryption

Bouncy Castle · Scala · Dec 1, 2026

## Summary

Recommendation: use envelope encryption (Option 3). It encrypts every sensitive field with AES-256-GCM under one data key (DEK), and protects that DEK once with the recipient's PGP public key.

- PGP per field (Option 1) wraps a new key with RSA for every cell. For 700M rows × 7 columns, that means about 4.9 billion RSA operations to decrypt, plus 300–450 extra bytes per cell.
- Envelope encryption needs one RSA operation per table and adds about 28 bytes per cell. It also detects tampering and still uses PGP to deliver the key.
- Both options use Bouncy Castle in Scala. The code is in [`FieldLevelEncryption.scala`](FieldLevelEncryption.scala).

## Scenario

Macy's encrypts `ssn` and `salary` in an `employees` table and sends the table to Citi. Only Citi can decrypt those fields. The other columns stay in clear text.

| emp_id | name | ssn | salary |
| --- | --- | --- | --- |
| 101 | Priya | 123-45-6789 | 85000 |
| 102 | Raj | 123-45-6789 | 92000 |

- Macy's holds Citi's PGP public key, `citi_pub.asc`.
- Citi holds its PGP private key and passphrase in its own secrets vault. Macy's never sees them.
- Rows 101 and 102 share an SSN on purpose. Both options give them different ciphertext.

## How envelope encryption works

Two keys do different jobs. A random data key (DEK) encrypts the data with fast AES. The recipient's public key, the key-encryption key (KEK), encrypts only that small DEK with slow RSA.

![Envelope encryption: DEK locks the data, KEK locks the DEK](images/envelope_encryption.png)

To decrypt, Citi reverses the path. Its private key unwraps the DEK, and the DEK decrypts the data. PGP itself works this way inside every message. The two options below differ only in how many envelopes they create: one per cell, or one per table.

## Option 1: PGP per field

Every cell becomes its own PGP message. That means a new AES key and an RSA wrap for every value, so cost grows with the number of cells.

![Option 1: PGP envelope per cell, encrypt and decrypt](images/option1_pgp_per_field.png)

**Encrypt (Macy's), for every `ssn` and `salary` cell**

1. Generate a new random AES-256 session key.
2. AES-encrypt the value and add an MDC integrity hash.
3. Wrap the session key with Citi's RSA public key, labeled with Citi's key ID (e.g. `0x1234ABCD`).
4. Store the ASCII-armored result: about 450 characters for an 11-character SSN.

**Decrypt (Citi), for every cell**

1. Read the key ID and match it to Citi's private key, which is unlocked once from Citi's vault.
2. Unwrap that cell's session key with one RSA private-key operation. This is the expensive step.
3. AES-decrypt and check the MDC. Any change to the value makes decryption fail.

Rows 101 and 102 hold the same SSN but get different ciphertext, because each cell has its own random key.

## Option 3: Envelope encryption (recommended)

One data key protects the whole table, and PGP protects that key once. Each cell costs only an AES-GCM operation, so RSA cost no longer grows with the number of cells.

![Option 3: envelope encryption, key setup once, AES-GCM per cell](images/option3_envelope_encryption.png)

**Encrypt (Macy's)**

1. Generate one random 256-bit data key (DEK) per table or per load.
2. Wrap the DEK once with Citi's PGP public key, producing `dek_for_citi.asc`. Send it over a separate channel from the data.
3. Keep the plain DEK in Macy's vault, never in the table.
4. For every cell, create a new random 12-byte nonce, then AES-GCM-encrypt the value with the DEK and an AAD of `emp_id|column`.
5. Store `nonce + ciphertext + 16-byte tag`, which is about 28 bytes more than the value.

**Decrypt (Citi)**

1. Unwrap the DEK once with Citi's PGP private key: one RSA operation.
2. Keep the DEK in memory and reuse it for every cell.
3. For every cell, AES-GCM-decrypt and verify the tag. A changed value, or a value copied into another row, fails because of the AAD.

Equal SSNs still get different ciphertext, because every cell has its own random nonce.

## Storing the key

Each data row stores a short `key_id`. The wrapped DEK lives once, in a separate key table or file. The plain DEK is never stored with the data.

| Approach | What each row holds | Cost at 700M rows | Verdict |
| --- | --- | --- | --- |
| `key_id` column + key table | ~10 bytes (`k2026-12`) | Negligible | Recommended |
| Wrapped DEK in every row | ~450 bytes, the same value repeated | ~300 GB of duplicates | Avoid |
| A new DEK per row | ~450 bytes + one RSA unwrap per row | Same as Option 1 | Avoid |

Rotation with `key_id`: new loads use `k2027-01` while old rows keep `k2026-12`, and both keep decrypting. A middle ground is one DEK per daily load or partition. That limits how much data one key exposes and still needs only a handful of RSA operations.

## Option 1 vs Option 3

At 700M rows × 7 columns (about 4.9 billion encrypted cells), Option 3 needs one RSA operation where Option 1 needs billions.

| | Option 1: PGP per field | Option 3: Envelope encryption |
| --- | --- | --- |
| Envelopes | ~4.9 billion | 1 per table (or per load) |
| RSA operations for Citi | ~4.9 billion | 1 |
| Added bytes per cell | ~300–450 | ~28 |
| Speed | Very slow (RSA per cell) | Fast (AES only) |
| Tamper detection | Yes (MDC) | Yes (GCM tag + AAD) |
| Value moved to another row detected | No | Yes (AAD = emp_id\|column) |
| What Citi needs | Its PGP private key | Its PGP private key (used once) + the wrapped DEK |
| Rotating keys | Re-encrypt every cell | Generate a new DEK, or just re-wrap the existing DEK if only Citi's key changes |
| Bouncy Castle modules | `bcpg` on every value | `bcpg` once for the DEK, `bcprov` AES-GCM per value |
| Uses PGP? | Yes, on every value | Yes, only to protect the DEK |

Neither option allows joins or filters on encrypted columns, because equal values get different ciphertext. If that's needed, add a keyed hash (HMAC) column, or use deterministic encryption (AES-SIV).

## Operational guidance

- Unlock the PGP private key once per worker, not once per cell. Passphrase decryption is expensive.
- Build one `FieldCrypto` per worker or partition and reuse it. Create a new `Cipher` and a new random 12-byte nonce for every cell.
- Never reuse a nonce with the same DEK. A repeated nonce breaks AES-GCM.
- Keep the plain DEK only in each company's vault. Send `dek_for_citi.asc` to Citi over a separate channel from the data.
- Store `key_id` beside the ciphertext so DEK rotation never breaks old rows.
- Cast decrypted numeric fields (such as `salary`) back to their original type.

## Files in this folder

| File | What it is |
| --- | --- |
| [`FieldLevelEncryption.scala`](FieldLevelEncryption.scala) | Bouncy Castle code: `Pgp` helper, `FieldCrypto` (AES-GCM), Option 1 and Option 3 classes, runnable demo |
| [`PGP_vs_CMS_explainer.html`](PGP_vs_CMS_explainer.html) | One-page visual explainer comparing PGP and CMS EnvelopedData (open in a browser) |
| [`images/`](images/) | The three flow diagrams used above |

Build requirements: Scala 2.13 or 3, Java 11+, `org.bouncycastle:bcprov-jdk18on` and `org.bouncycastle:bcpg-jdk18on` (latest versions).
