"""The public half of the release signing key. It is not a secret.

The app installs only updates signed with the matching private key. While this is empty
the app installs none. Fill it in with:

    python sign_provider_release.py new-key --key <file outside this repository>
"""
RELEASE_PUBLIC_KEY = ""
