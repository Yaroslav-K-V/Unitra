# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability, please open a private security advisory on GitHub
(or email the maintainer directly). Do **not** create a public issue.

## Secrets & Credential Hygiene

Unitra is a **local-first** tool. Real API keys, tokens, and credentials must **never** leave your machine.

### Rules

- **Never commit** real secrets in any file.
- `.env`, `.env.local`, `.env.*`, and the entire `data/` directory are already ignored by `.gitignore`.
- Use `.env.example` as a template only.

### Recommended Workflow

```bash
# 1. Copy the example
cp .env.example .env          # or .env.local

# 2. Fill real values only in the local file
$EDITOR .env

# 3. Gitleaks (secret scanner) runs automatically via pre-commit and in CI
```

### Tools That Protect You

| Layer       | Tool              | What it catches                     | When it runs          |
|-------------|-------------------|-------------------------------------|-----------------------|
| Local       | Gitleaks          | API keys, private keys, tokens      | `git commit` (staged) |
| CI          | Gitleaks          | Same, across full history           | Every push + PR       |
| CI          | Bandit            | Python security issues              | Every push + PR       |
| CI          | pip-audit         | Known vulnerable Python packages    | Every push + PR       |
| CI          | npm audit         | Vulnerable JS dependencies          | Every push + PR       |

### If You Accidentally Commit a Secret

1. Rotate / revoke the key immediately.
2. Remove it from git history (e.g. using `git filter-repo` or BFG).
3. Contact the maintainer.

## Dependency Security

We run the following automated checks on every push and weekly:

- Python: Bandit + pip-audit
- JavaScript: npm audit (high/critical only)
- Secrets: Gitleaks

## Supported Versions

Only the latest commit on the `main` branch is supported for security updates.

## License

See [LICENSE](LICENSE) (MIT).
