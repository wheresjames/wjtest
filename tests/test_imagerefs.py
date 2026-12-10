"""Container image references and registries: full references,
what a failed pull means, the engine's logins (never their secrets), a repository's tags,
and Update moving a pinned digest."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from wjtest.containers import imagerefs


@pytest.mark.parametrize("ref,want", [
    ("ubuntu", "docker.io/library/ubuntu:latest"),
    ("ubuntu:24.04", "docker.io/library/ubuntu:24.04"),
    ("acme/build-env:2.3", "docker.io/acme/build-env:2.3"),
    ("docker.io/library/debian:13", "docker.io/library/debian:13"),
    ("index.docker.io/library/debian:13", "docker.io/library/debian:13"),
    ("ghcr.io/acme/build-env:2.3", "ghcr.io/acme/build-env:2.3"),
    ("localhost:5000/team/base", "localhost:5000/team/base:latest"),
    ("registry.example.com/team/base:1", "registry.example.com/team/base:1"),
    ("ubuntu@sha256:" + "a" * 64, "docker.io/library/ubuntu@sha256:" + "a" * 64),
    ("fedora:41@sha256:" + "b" * 64, "docker.io/library/fedora:41@sha256:" + "b" * 64),
])
def test_references_in_full(ref, want):
    assert imagerefs.full(ref) == want


def test_a_repositorys_name_is_what_digests_are_recorded_against():
    r = imagerefs.parse("ubuntu:24.04")
    assert (r.registry, r.repo, r.tag, r.name) == ("docker.io", "library/ubuntu", "24.04", "docker.io/library/ubuntu")


@pytest.mark.parametrize("text,ref,want", [
    ("Error response from daemon: unauthorized: authentication required", "ghcr.io/acme/x:1",
     "ghcr.io needs a login: docker login ghcr.io (a GitHub token with read:packages"),
    ("pull access denied for acme/private, repository does not exist or may require 'docker login'", "acme/private",
     "no such image, or it's private: docker login"),
    ("no basic auth credentials", "123456789012.dkr.ecr.eu-west-1.amazonaws.com/app:1",
     "aws ecr get-login-password --region eu-west-1 | docker login --username AWS"),
    ("denied: Permission denied", "europe-docker.pkg.dev/p/r/img:1", "gcloud auth configure-docker europe-docker.pkg.dev"),
    ("manifest unknown: manifest unknown", "ubuntu:99.99", "no such image or tag: docker.io/library/ubuntu:99.99"),
    ("toomanyrequests: You have reached your pull rate limit", "ubuntu", "Docker Hub's pull limit"),
    ("dial tcp: lookup registry.example.com: no such host", "registry.example.com/a:1", "can't be reached"),
])
def test_what_a_failed_pull_means(text, ref, want):
    assert want in imagerefs.explain(text, ref)


def test_an_unknown_error_is_left_as_it_is():
    assert imagerefs.explain("something else entirely", "ubuntu") is None


def test_logins_are_read_by_registry_never_their_secrets(tmp_path, monkeypatch):
    docker = tmp_path / "docker"
    docker.mkdir()
    (docker / "config.json").write_text(json.dumps({
        "auths": {"https://index.docker.io/v1/": {"auth": "c2VjcmV0"}, "ghcr.io": {"auth": "dG9rZW4="}},
        "credHelpers": {"123456789012.dkr.ecr.eu-west-1.amazonaws.com": "ecr-login"},
        "credsStore": "desktop"}))
    monkeypatch.setenv("DOCKER_CONFIG", str(docker))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("HOME", str(tmp_path))
    found = imagerefs.logins()
    by = {x["registry"]: x["how"] for x in found}
    assert by == {"docker.io": "login", "ghcr.io": "login",
                  "123456789012.dkr.ecr.eu-west-1.amazonaws.com": "helper ecr-login", "*": "default helper desktop"}
    assert "c2VjcmV0" not in json.dumps(found) and "dG9rZW4=" not in json.dumps(found)


def test_docker_hubs_tags(monkeypatch):
    asked = []

    def fake(req, timeout=15):
        asked.append(req.full_url)
        return io.BytesIO(json.dumps({"results": [{"name": "24.04"}, {"name": "22.04"}]}).encode())
    monkeypatch.setattr(imagerefs.urllib.request, "urlopen", fake)
    assert imagerefs.tags("ubuntu") == ["24.04", "22.04"]
    assert asked[0].startswith("https://hub.docker.com/v2/repositories/library/ubuntu/tags?")

    def missing(req, timeout=15):
        raise urllib.error.HTTPError(req.full_url, 404, "nope", {}, None)
    monkeypatch.setattr(imagerefs.urllib.request, "urlopen", missing)
    with pytest.raises(imagerefs.TagsError, match="no such repository"):
        imagerefs.tags("acme/nothing")


def test_other_registries_list_tags_with_skopeo_or_say_so(monkeypatch):
    monkeypatch.setattr(imagerefs.shutil, "which", lambda name: None)
    with pytest.raises(imagerefs.TagsError, match="skopeo"):
        imagerefs.tags("ghcr.io/acme/build-env")


def test_update_moves_a_pinned_digest_in_the_blueprint(monkeypatch):
    """Update on a target pinned by digest: the tag resolved again, the new digest saved in its
    blueprint (a built-in one, pulling its tag afresh anyway, is left alone)."""
    from wjtest.catalog import blueprints
    from wjtest.providers import container
    old, new = "sha256:" + "1" * 64, "sha256:" + "2" * 64
    blueprints.save("acme-xfce", {"blueprint": {"extends": "debian-13-xfce", "version": "1"},
                                  "source": {"kind": "container", "image": "docker.io/library/ubuntu:22.04", "digest": old},
                                  "system": {"family": "apt"}})
    said = []
    monkeypatch.setattr(imagerefs, "resolve", lambda e, ref: (new, None))
    assert container.refresh_digest("docker", "acme-xfce", say=said.append)
    assert blueprints.load("acme-xfce").own["source"]["digest"] == new
    assert "moved" in said[-1] and old[:19] in said[-1] and new[:19] in said[-1]
    assert container.refresh_digest("docker", "acme-xfce", say=said.append) and "still" in said[-1]
    monkeypatch.setattr(imagerefs, "resolve", lambda e, ref: ("", "ghcr.io needs a login: docker login ghcr.io"))
    assert not container.refresh_digest("docker", "acme-xfce", say=said.append) and "login" in said[-1]
    assert container.refresh_digest("docker", "debian-13-xfce", say=said.append)      # built in: nothing pinned here
