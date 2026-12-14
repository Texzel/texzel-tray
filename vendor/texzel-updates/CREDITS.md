# Credits

## Run time dependencies

* python-tuf (`tuf`), the reference Python implementation of The Update Framework. It writes and checks all metadata. Licence: MIT or Apache-2.0.
* securesystemslib, the signing and key code that python-tuf uses. Licence: MIT.
* pyrage, Python bindings for the Rust age library. It encrypts and decrypts the private key files. Licence: MIT.
* cryptography, pulled in by securesystemslib for Ed25519. Licence: Apache-2.0 or BSD.
* PyYAML, reads the revocation list before it is signed. Licence: MIT.

## Ideas it builds on

* The Update Framework specification (theupdateframework.github.io/specification/latest).
* The age file format (age-encryption.org). Key files written here open with the standard `age` command line tool too.
* The publish order (upload, check that the files download, then publish the signed list) comes from the release scripts of MorpheApp.

## Test data

The tests make their own throwaway keys and small files. No real key or release is included.
