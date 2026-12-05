import datetime
import time

import dns.resolver
import josepy as jose
from acme import challenges, crypto_util, messages
from acme import client as acme_client
from acme import errors as acme_errors
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

STAGING_DIRECTORY = "https://acme-staging-v02.api.letsencrypt.org/directory"
PROD_DIRECTORY = "https://acme-v02.api.letsencrypt.org/directory"
USER_AGENT = "acme-deploy"


def new_ec_key_pem():
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )


def jwk_from_pem(pem_bytes):
    try:
        return jose.JWKEC.load(pem_bytes)
    except Exception:  # noqa: BLE001
        return jose.JWKRSA.load(pem_bytes)


def _txt_values(resolver, fqdn):
    return {b"".join(r.strings).decode() for r in resolver.resolve(fqdn, "TXT")}


def wait_dns_propagation(fqdn, expected_value, apex, timeout=420):
    """等 TXT 生效：权威 NS 或系统解析器任一看到就算通过。

    只用权威 NS 会在某些网络环境下一直失败（到 53 端口的直连被挡），
    系统解析器兜底更稳，也足够说明记录已生效。
    """
    authoritative = None
    try:
        ns_targets = [str(r.target) for r in dns.resolver.resolve(apex, "NS")]
        nameservers = []
        for target in ns_targets:
            try:
                nameservers += [str(a) for a in dns.resolver.resolve(target, "A")]
            except Exception:  # noqa: BLE001, S112
                continue
        if nameservers:
            authoritative = dns.resolver.Resolver(configure=False)
            authoritative.nameservers = nameservers
            authoritative.lifetime = 10
    except Exception:  # noqa: BLE001
        authoritative = None

    system = dns.resolver.Resolver()
    system.lifetime = 10

    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        for resolver in (authoritative, system):
            if resolver is None:
                continue
            try:
                if expected_value in _txt_values(resolver, fqdn):
                    return
            except Exception as exc:  # noqa: BLE001
                last_error = exc
        time.sleep(5)
    raise TimeoutError(
        f"TXT {fqdn} not visible after {timeout}s (last error: {last_error})"
    )


class LEClient:
    def __init__(self, account_key_pem, email, staging=False):
        jwk = jwk_from_pem(account_key_pem)
        alg = jose.ES256 if isinstance(jwk, jose.JWKEC) else jose.RS256
        self.net = acme_client.ClientNetwork(jwk, alg=alg, user_agent=USER_AGENT)
        directory_url = STAGING_DIRECTORY if staging else PROD_DIRECTORY
        directory = messages.Directory.from_json(self.net.get(directory_url).json())
        self.client = acme_client.ClientV2(directory, self.net)
        regr = messages.NewRegistration.from_data(
            email=email, terms_of_service_agreed=True
        )
        try:
            self.client.new_account(regr)
        except acme_errors.ConflictError as e:
            location = getattr(e, "location", None) or (e.args[0] if e.args else None)
            if not location:
                raise
            self.net.account = messages.RegistrationResource(uri=location)

    def obtain_certificate(self, domain, set_txt, del_txt, wait_txt, timeout=180):
        domain_key_pem = new_ec_key_pem()
        csr_pem = crypto_util.make_csr(domain_key_pem, [domain])
        orderr = self.client.new_order(csr_pem)
        handles = []
        try:
            for authz in orderr.authorizations:
                challb = next(
                    c for c in authz.body.challenges if c.typ == challenges.DNS01.typ
                )
                response, validation = challb.response_and_validation(self.net.key)
                fqdn = f"_acme-challenge.{authz.body.identifier.value}"
                handles.append(set_txt(fqdn, validation))
                wait_txt(fqdn, validation)
                self.client.answer_challenge(challb, response)
            deadline = datetime.datetime.now() + datetime.timedelta(seconds=timeout)
            orderr = self.client.poll_and_finalize(orderr, deadline=deadline)
            return orderr.fullchain_pem.encode(), domain_key_pem
        finally:
            for h in handles:
                try:
                    del_txt(h)
                # Cleanup must not mask issuance failures.
                except Exception:  # noqa: BLE001, S110
                    pass
