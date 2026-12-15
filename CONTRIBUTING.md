# Contributing to Texzel tray

Thank you for helping. This page tells you how to send a change.

## Before you start

1. Look at the open issues. Your idea may be there.
2. For a big change, open an issue first and describe it. We can agree on the plan before you write code.
3. Read the README for how to build and test this repository.

## Sign the CLA

Every contributor signs the Contributor Licence Agreement once (see [CLA.md](CLA.md)). You keep your copyright and the right to be named as the author. The agreement lets the owner, Sajid Ahamed, offer your work under the open source licence and under other licences.

How to sign:

1. Open a pull request.
2. The owner asks you to sign, in a comment.
3. Reply with this sentence, in one line:

   `I have read the CLA Document and I hereby sign the CLA`

4. The owner signs too, in a reply. The agreement starts when both have signed.

You sign only once.

## The licence of your change

* Code you send to the tray is licensed under AGPL-3.0-or-later. The CLA lets the owner also offer it under other licences.
* The name Texzel and the logo are not open licensed. See [TRADEMARKS.md](TRADEMARKS.md).

## How to send a change

1. Fork the repository and make a branch.
2. Make one change for one purpose. Keep the diff small.
3. Follow the style of the code around your change.
4. Add or change tests. Run the tests before you send the change:

   * `uv run pytest`

5. Write the commit message in plain English. Say what changed and why.
6. Open a pull request. Say what you changed and how you tested it.

## How to write text

This applies to docs, screens, help text and error messages.

* Use plain English. Write for a reader in grade 5. Follow ASD-STE100 (Simplified Technical English).
* Write one idea in each sentence. Use the active voice.
* Do not use dashes as punctuation. Use a period, a comma or brackets.
* Use one word for one thing in all places.

## Credits

If you add a dependency, a font or code from another project, add it to `CREDITS.md` and `THIRD_PARTY_NOTICES.md` with its licence and a link. Check that the licence works with the AGPL-3.0-or-later. Do not add a GPL codec library to the audio path.

## Security

Do not open a public issue for a security problem. Email licensing@texzel.com instead.
