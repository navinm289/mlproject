# Spark envelope encryption and decryption

In this example, a Spark task generates a 256-bit AES data encryption key (DEK). Two sensitive columns in a row can share the same DEK. Each cell has its own initialization vector (IV) and authentication tag.

## Encryption

![Spark task wraps a DEK with the RSA public key and encrypts sensitive cells with AES-GCM before writing Parquet](./encrypt.png)

[Edit the encryption diagram](./encrypt.mmd)

The task wraps each new DEK once with the recipient’s RSA public key. It copies the resulting Base64 string into `dek_wrapped` for each row that uses that DEK. Each sensitive column holds a Base64 encoding of the IV, ciphertext and authentication tag, in that order.

The IV must be unique for every encryption under the same key. The column name and stable row ID supply the additional authenticated data (AAD) that binds each cell to its location.

## Decryption

![Spark task reuses a cached DEK or unwraps it with the private key, then verifies each cell before returning plaintext](./decrypt.png)

[Edit the decryption diagram](./decrypt.mmd)

The reader looks up the wrapped key in a bounded, task-local cache. On a miss, the authorized reader decodes the wrapped key and uses the matching RSA private key to recover the original DEK. On a hit, it skips the RSA operation. Different Spark tasks can encounter the same wrapped key, so each may have to unwrap it independently.

For each cell, the reader decodes the stored value and reconstructs the exact AAD bytes used during encryption. It releases plaintext only after AES-GCM verifies the tag. A failed unwrap or tag check must stop that operation without exposing plaintext.

## References

- [NIST SP 800-38D, sections 7 and 8](https://doi.org/10.6028/NIST.SP.800-38D)
- [RFC 8017, section 7.1 on RSAES-OAEP](https://www.rfc-editor.org/rfc/rfc8017.html#section-7.1)
