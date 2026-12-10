# Maintaining the profile

`README.md` contains the handwritten profile and the eight most recent posts from the blog. The updater replaces only the content between the `BLOG-POST-LIST` markers. Edit [profile.config.json](../profile.config.json) to change the blog URL, feed URL or post count.

The [Profile workflow](../.github/workflows/profile.yml) tests relevant pushes and pull requests. On `master`, it refreshes Writing every six hours, after relevant pushes, and when manually dispatched. It commits only README changes. If fetching or validating the feed fails, the last published list remains available.

Run the tests and refresh locally with Python 3.11 or later:

```sh
python -m unittest discover -s tests -v
python scripts/update_profile.py
```
