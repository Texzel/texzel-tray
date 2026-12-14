# Contributing to texzel-updates

Thank you for helping. This page tells you how to send a change.

## Before you start

1. Look at the open issues. Your idea may be there.
2. For a big change, open an issue first and describe it. We can agree on the plan before you write code.
3. Read the README for how to build and test this repository.

## Sign the CLA

Every contributor signs the Contributor Licence Agreement once (see [CLA.md](CLA.md)). You keep your copyright. The agreement lets the owner, Sajid Ahamed, offer your work under the open source licence and under other licences.

How to sign:

1. Open a pull request.
2. A bot named CLA Assistant adds a comment. It asks you to sign.
3. Reply with this sentence, in one line:

   `I have read the CLA Document and I hereby sign the CLA`

4. The check turns green. It does not ask you again.

If the check does not run, add a comment with the word `recheck`.

**Status:** the CLA Assistant is not turned on yet. Until then the owner reviews each contribution by hand and asks for the signature by message.

## The licence of your change

* Code you send here is licensed under Apache-2.0.
* The name Texzel and the logo are not open licensed. See [TRADEMARKS.md](TRADEMARKS.md).

## How to send a change

1. Fork the repository and make a branch.
2. Make one change for one purpose. Keep the diff small.
3. Follow the style of the code around your change.
4. Add or change tests. Run `uv run pytest -q` and `bash tools/ci.sh` before you send the change.
5. Write the commit message in plain English. Say what changed and why.
6. Open a pull request. Say what you changed and how you tested it.

A change to the folder layout or to the custom target fields breaks every client that reads them. Open an issue first.

## How to write text

This applies to docs, help text and error messages.

* Use plain English. Follow ASD-STE100 (Simplified Technical English).
* Write one idea in each sentence. Use the active voice.
* Do not use dashes as punctuation. Use a period, a comma or brackets.
* Call add-ons **Extensions**. Do not write "plugin".
* Use one word for one thing in all places.

## Credits

If you add a dependency, add it to `CREDITS.md` with its licence. It must work with Apache-2.0.

## Security

Do not describe a security problem in a public issue. Open an issue that only asks for a private contact, and the owner will answer with one.
