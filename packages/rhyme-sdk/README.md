# rhyme-sdk (renamed to entrove-sdk)

0.2.0 is the last release of `rhyme-sdk`; the project is archived. New versions are released as `entrove-sdk`.

This package is now [`entrove-sdk`](https://pypi.org/project/entrove-sdk/), imported as `entrove`. Installing `rhyme-sdk` installs `entrove-sdk` and a deprecated `rhyme` module that re-exports it under the old names (`Rhyme`, `AsyncRhyme`, `RhymeClient`, `AsyncRhymeClient`, `RhymeError`, `rhyme.testing.FakeRhyme`), with a `DeprecationWarning`.

To migrate, `pip uninstall rhyme-sdk && pip install entrove-sdk` and import from `entrove`. See [Migrating from rhyme-sdk](https://github.com/RhymeHQ/entrove-python-sdk#migrating-from-rhyme-sdk).
