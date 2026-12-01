from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock
from time import monotonic

import httpx


@dataclass(frozen=True)
class ConnectionSettings:
    base_url: str
    auth_mode: str
    username: str
    password: str
    token: str


class SuwayomiClient:
    def __init__(self, user_agent: str, *, follow_redirects: bool = True) -> None:
        self._http = httpx.Client(
            headers={"User-Agent": user_agent},
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
            follow_redirects=follow_redirects,
        )
        self._token_lock = Lock()
        self._token_settings: ConnectionSettings | None = None
        self._access_token = ""

    def close(self) -> None:
        self._http.close()

    @staticmethod
    def _remaining(deadline: float) -> float:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("Suwayomi request timed out")
        return remaining

    def _bearer_token(
        self, settings: ConnectionSettings, deadline: float, rejected: str = ""
    ) -> str:
        if not self._token_lock.acquire(timeout=self._remaining(deadline)):
            raise TimeoutError("Suwayomi JWT login timed out")
        try:
            if self._token_settings != settings:
                self._token_settings = settings
                self._access_token = settings.token
            if self._access_token and self._access_token != rejected:
                return self._access_token
            if not settings.username:
                raise RuntimeError(
                    "JWT 认证需要有效的 token 或 Suwayomi 用户名和密码。"
                )
            response = self._http.post(
                f"{settings.base_url}/api/graphql",
                json={
                    "query": (
                        "mutation($u:String!,$p:String!){"
                        "login(input:{username:$u,password:$p}){accessToken}"
                        "}"
                    ),
                    "variables": {"u": settings.username, "p": settings.password},
                },
                headers={"Accept": "application/json"},
                timeout=self._remaining(deadline),
                follow_redirects=False,
            )
            if self._http.follow_redirects:
                origin = response.request.url
                for _ in range(self._http.max_redirects):
                    redirect = response.next_request
                    if redirect is None:
                        break
                    target = redirect.url
                    if (target.scheme, target.host, target.port) != (
                        origin.scheme,
                        origin.host,
                        origin.port,
                    ):
                        raise RuntimeError(
                            "JWT 登录接口重定向到了其他地址，请填写最终的 Suwayomi 服务地址。"
                        )
                    redirect.extensions["timeout"] = httpx.Timeout(
                        self._remaining(deadline)
                    ).as_dict()
                    response = self._http.send(redirect, follow_redirects=False)
                if response.next_request is not None:
                    raise httpx.TooManyRedirects(
                        "Too many redirects during Suwayomi JWT login",
                        request=response.request,
                    )
            response.raise_for_status()
            data = response.json()
            if errors := data.get("errors"):
                raise RuntimeError(errors[0].get("message", "JWT login error"))
            login = (data.get("data") or {}).get("login") or {}
            if not (token := login.get("accessToken")):
                raise RuntimeError(
                    "JWT 登录响应里没有 accessToken，请检查 Suwayomi 认证配置。"
                )
            self._access_token = token
            return token
        finally:
            self._token_lock.release()

    def graphql(
        self, settings: ConnectionSettings, query: str, variables: dict, timeout: float
    ) -> dict:
        deadline = monotonic() + timeout
        token = ""
        for attempt in range(2):
            headers = {"Accept": "application/json"}
            auth = None
            if settings.auth_mode == "jwt":
                token = self._bearer_token(settings, deadline, rejected=token)
                headers["Authorization"] = f"Bearer {token}"
            elif settings.auth_mode == "basic" and settings.username:
                auth = (settings.username, settings.password)
            response = self._http.post(
                f"{settings.base_url}/api/graphql",
                json={"query": query, "variables": variables},
                headers=headers,
                auth=auth,
                timeout=self._remaining(deadline),
            )
            data = response.json() if response.is_success else {}
            errors = data.get("errors") or []
            unauthorized = response.status_code == 401 or any(
                "unauthorized" in str(error.get("message", "")).lower()
                or "not authorized" in str(error.get("message", "")).lower()
                for error in errors
                if isinstance(error, dict)
            )
            if unauthorized and token and settings.username and attempt == 0:
                continue
            response.raise_for_status()
            if errors:
                raise RuntimeError(errors[0].get("message", "GraphQL error"))
            return data
        raise RuntimeError("Suwayomi GraphQL request failed")

    @contextmanager
    def asset(
        self, settings: ConnectionSettings, url: str, timeout: float
    ) -> Iterator[httpx.Response]:
        deadline = monotonic() + timeout
        base = httpx.URL(settings.base_url)
        target = httpx.URL(url)
        same_origin = (base.scheme, base.host, base.port) == (
            target.scheme,
            target.host,
            target.port,
        )
        token = ""
        for attempt in range(2):
            headers = {"Referer": f"{settings.base_url}/"}
            auth = None
            if same_origin and settings.auth_mode == "jwt":
                token = self._bearer_token(settings, deadline, rejected=token)
                headers["Authorization"] = f"Bearer {token}"
            elif same_origin and settings.auth_mode == "basic" and settings.username:
                auth = (settings.username, settings.password)
            with self._http.stream(
                "GET",
                target,
                headers=headers,
                auth=auth,
                timeout=self._remaining(deadline),
            ) as response:
                if (
                    response.status_code == 401
                    and token
                    and settings.username
                    and attempt == 0
                ):
                    continue
                response.raise_for_status()
                yield response
                return
