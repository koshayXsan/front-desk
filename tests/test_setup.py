import tomllib


def test_vercel_installs_the_same_libraries():
    """Vercel reads pyproject.toml, everything else reads requirements.txt."""
    with open("pyproject.toml", "rb") as f:
        vercel = tomllib.load(f)["project"]["dependencies"]
    with open("requirements.txt", encoding="utf-8") as f:
        ours = [line.strip() for line in f if line.strip()]
    assert vercel == ours
