import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit

from .auth import _instagram_version, _threads_version
from .content import Campaign, PublicMedia
from .models import PlatformPublishPlan, PublishAsset, PublishErrorCategory, StoredToken
from .transport import MetaProviderError, MetaTransport


@dataclass(frozen=True)
class PlatformResult:
    container_id: str
    post_id: str


InstagramProgressCallback = Callable[[dict[str, Any]], None]


def assets_for_plan(plan, assets):
    lookup = {asset.asset_id: asset for asset in assets}
    if plan.platform.value == "instagram" and not plan.asset_ids:
        raise MetaProviderError(PublishErrorCategory.MEDIA_NOT_READY)
    if len(set(plan.asset_ids)) != len(plan.asset_ids) or any(asset_id not in lookup for asset_id in plan.asset_ids):
        raise MetaProviderError(PublishErrorCategory.MEDIA_NOT_READY)
    return [lookup[asset_id] for asset_id in plan.asset_ids]


def publication_permalink(transport: MetaTransport, token: StoredToken, post_id: str) -> str | None:
    import re
    from urllib.parse import urlsplit

    if re.fullmatch(r"[0-9]{1,64}", post_id) is None:
        return None
    if token.platform.value == "instagram":
        url = f"https://graph.instagram.com/{_instagram_version()}/{post_id}"
        expected = {"www.instagram.com", "instagram.com"}
        metadata = transport.request("GET", url, params={"fields": "id,permalink",
                                                          "access_token": token.access_token})
    else:
        url = f"https://graph.threads.net/{_threads_version()}/{post_id}"
        expected = {"www.threads.net", "threads.net", "www.threads.com", "threads.com"}
        metadata = transport.request("GET", url, params={"fields": "id,permalink"},
                                     headers={"authorization": f"Bearer {token.access_token}"})
    link = metadata.get("permalink")
    if not isinstance(link, str) or str(metadata.get("id")) != post_id:
        return None
    parsed = urlsplit(link)
    return link if parsed.scheme == "https" and parsed.netloc in expected and parsed.path else None


class InstagramPublisher:
    def __init__(
        self,
        transport: MetaTransport,
        media: PublicMedia,
        sleep: Callable[[float], None] = time.sleep,
        poll_attempts: int = 60,
    ):
        self.transport = transport
        self.media = media
        self.sleep = sleep
        self.poll_attempts = poll_attempts

    def publish(
        self,
        campaign: Campaign,
        token: StoredToken,
        plan: PlatformPublishPlan,
        assets: list[PublishAsset],
        progress: InstagramProgressCallback | None = None,
    ) -> PlatformResult:
        assets = assets_for_plan(plan, assets)
        base = f"https://graph.instagram.com/{_instagram_version()}"
        token_params = {"access_token": token.access_token}
        media_roles = {item.id: item.role for item in campaign.state.items}
        try:
            if plan.format == "carousel":
                children: list[str] = []
                for media_index, asset in enumerate(assets, start=1):
                    parameters = self._asset_parameters(
                        campaign,
                        asset,
                        include_ai_label=False,
                    )
                    parameters["is_carousel_item"] = "true"
                    if asset.kind == "video":
                        parameters["media_type"] = "VIDEO"
                    child = self._create(
                        base,
                        token.account_id,
                        parameters,
                        token_params,
                        operation="instagram.create_carousel_child",
                        progress=progress,
                        media_index=media_index,
                        media_role=media_roles.get(asset.item_id),
                    )
                    children.append(child)
                    if asset.kind == "video":
                        self._poll(
                            base,
                            child,
                            token_params,
                            operation="instagram.poll_carousel_child",
                            progress=progress,
                            media_index=media_index,
                            media_role=media_roles.get(asset.item_id),
                        )
                container_id = self._create(
                    base,
                    token.account_id,
                    {
                        "media_type": "CAROUSEL",
                        "children": ",".join(children),
                        "caption": campaign.state.instagram_caption,
                        **(
                            {"is_ai_generated": "true"}
                            if any(asset.is_ai_generated for asset in assets)
                            else {}
                        ),
                    },
                    token_params,
                    operation="instagram.create_carousel_parent",
                    progress=progress,
                )
                self._poll(
                    base,
                    container_id,
                    token_params,
                    operation="instagram.poll_carousel_parent",
                    progress=progress,
                )
            else:
                asset = assets[0]
                parameters = self._asset_parameters(campaign, asset)
                parameters["caption"] = campaign.state.instagram_caption
                if asset.kind == "video":
                    parameters.update({"media_type": "REELS", "share_to_feed": "true"})
                    if asset.cover_asset_id:
                        parameters["cover_url"] = self.media.url(campaign.id, asset.cover_asset_id)
                container_id = self._create(
                    base,
                    token.account_id,
                    parameters,
                    token_params,
                    operation="instagram.create_single_media",
                    progress=progress,
                    media_index=1,
                    media_role=media_roles.get(asset.item_id),
                )
                if asset.kind == "video":
                    self._poll(
                        base,
                        container_id,
                        token_params,
                        operation="instagram.poll_single_video",
                        progress=progress,
                        media_index=1,
                        media_role=media_roles.get(asset.item_id),
                    )
        except MetaProviderError as error:
            if error.category is PublishErrorCategory.PUBLISH_FAILED:
                raise MetaProviderError(
                    PublishErrorCategory.MEDIA_UPLOAD_FAILED,
                    code=error.code,
                    subcode=error.subcode,
                    ambiguous=error.ambiguous,
                    diagnostic=error.diagnostic,
                ) from error
            raise

        published = self._request(
            "POST",
            f"{base}/{token.account_id}/media_publish",
            request_params={"creation_id": container_id},
            token_params=token_params,
            operation="instagram.publish_media",
            progress=progress,
        )
        post_id = published.get("id")
        if not isinstance(post_id, str) or not post_id.strip():
            error = MetaProviderError(PublishErrorCategory.PUBLISH_FAILED, ambiguous=True)
            self._emit_failure(
                progress,
                operation="instagram.publish_media",
                error=error,
                request_shape=self._request_shape({"creation_id": container_id}),
            )
            raise error
        self._emit(progress, {
            "event": "publish_succeeded",
            "operation": "instagram.publish_media",
            "provider_media_id": post_id,
            "provider_container_id": container_id,
        })
        return PlatformResult(container_id=container_id, post_id=post_id)

    def _asset_parameters(
        self,
        campaign: Campaign,
        asset: PublishAsset,
        *,
        include_ai_label: bool = True,
    ) -> dict[str, str]:
        parameters = {
            "video_url" if asset.kind == "video" else "image_url": (
                self.media.url(campaign.id, asset.asset_id)
                if asset.kind == "video"
                else self.media.instagram_url(campaign, asset.asset_id)
            ),
        }
        if include_ai_label and asset.is_ai_generated:
            parameters["is_ai_generated"] = "true"
        return parameters

    def _create(
        self,
        base: str,
        account_id: str,
        parameters: dict[str, str],
        token_params: dict[str, str],
        *,
        operation: str,
        progress: InstagramProgressCallback | None,
        media_index: int | None = None,
        media_role: str | None = None,
    ) -> str:
        response = self._request(
            "POST",
            f"{base}/{account_id}/media",
            request_params=parameters,
            token_params=token_params,
            operation=operation,
            progress=progress,
            media_index=media_index,
            media_role=media_role,
        )
        container_id = str(response.get("id", ""))
        if not container_id:
            error = MetaProviderError(PublishErrorCategory.MEDIA_UPLOAD_FAILED)
            self._emit_failure(
                progress,
                operation=operation,
                error=error,
                request_shape=self._request_shape(parameters),
                media_index=media_index,
                media_role=media_role,
            )
            raise error
        self._emit(progress, {
            "event": "operation_succeeded",
            "operation": operation,
            "media_index": media_index,
            "media_role": media_role,
            "provider_container_id": container_id,
        })
        return container_id

    def _poll(
        self,
        base: str,
        container_id: str,
        token_params: dict[str, str],
        *,
        operation: str,
        progress: InstagramProgressCallback | None,
        media_index: int | None = None,
        media_role: str | None = None,
    ) -> None:
        request_shape = self._request_shape({"fields": "status_code,status"})
        self._emit(progress, {
            "event": "operation_started",
            "operation": operation,
            "http_method": "GET",
            "media_index": media_index,
            "media_role": media_role,
            "request_shape": request_shape,
        })
        for attempt in range(self.poll_attempts):
            try:
                response = self.transport.request(
                    "GET",
                    f"{base}/{container_id}",
                    params={"fields": "status_code,status", **token_params},
                )
            except MetaProviderError as error:
                self._emit_failure(
                    progress,
                    operation=operation,
                    error=error,
                    request_shape=request_shape,
                    media_index=media_index,
                    media_role=media_role,
                )
                raise
            status = str(response.get("status_code", "")).upper()
            if status in {"FINISHED", "PUBLISHED"}:
                self._emit(progress, {
                    "event": "operation_succeeded",
                    "operation": operation,
                    "media_index": media_index,
                    "media_role": media_role,
                    "provider_container_id": container_id,
                    "provider_status": status,
                })
                return
            if status in {"ERROR", "EXPIRED"}:
                error = MetaProviderError(
                    PublishErrorCategory.MEDIA_UPLOAD_FAILED,
                    diagnostic={
                        "http_status": 200,
                        "error_type": "container_status",
                        "error_message": MetaTransport._safe_text(response.get("status"), 500),
                        "error_code": None,
                        "error_subcode": None,
                        "is_transient": False,
                        "error_user_title": None,
                        "error_user_msg": None,
                        "fbtrace_id": None,
                        "ambiguous": False,
                    },
                )
                self._emit_failure(
                    progress,
                    operation=operation,
                    error=error,
                    request_shape=request_shape,
                    media_index=media_index,
                    media_role=media_role,
                )
                raise error
            if attempt + 1 < self.poll_attempts:
                self.sleep(3)
        error = MetaProviderError(
            PublishErrorCategory.MEDIA_NOT_READY,
            diagnostic={
                "http_status": 200,
                "error_type": "container_processing_timeout",
                "error_message": (
                    f"Container not ready after {self.poll_attempts} checks; "
                    f"last status: {status or 'UNKNOWN'}"
                ),
                "error_code": None,
                "error_subcode": None,
                "is_transient": True,
                "error_user_title": None,
                "error_user_msg": None,
                "fbtrace_id": None,
                "ambiguous": False,
            },
        )
        self._emit_failure(
            progress,
            operation=operation,
            error=error,
            request_shape=request_shape,
            media_index=media_index,
            media_role=media_role,
        )
        raise error

    def _request(
        self,
        method: str,
        url: str,
        *,
        request_params: dict[str, str],
        token_params: dict[str, str],
        operation: str,
        progress: InstagramProgressCallback | None,
        media_index: int | None = None,
        media_role: str | None = None,
    ) -> dict[str, Any]:
        request_shape = self._request_shape(request_params)
        self._emit(progress, {
            "event": "operation_started",
            "operation": operation,
            "http_method": method.upper(),
            "media_index": media_index,
            "media_role": media_role,
            "request_shape": request_shape,
        })
        try:
            return self.transport.request(
                method,
                url,
                params={**request_params, **token_params},
            )
        except MetaProviderError as error:
            self._emit_failure(
                progress,
                operation=operation,
                error=error,
                request_shape=request_shape,
                media_index=media_index,
                media_role=media_role,
            )
            raise

    @staticmethod
    def _request_shape(parameters: dict[str, Any]) -> dict[str, Any]:
        parameter_names = sorted(parameters)
        image_url = parameters.get("image_url")
        parsed_image_url = urlsplit(image_url) if isinstance(image_url, str) else None
        children = parameters.get("children")
        children_count = (
            len([value for value in children.split(",") if value])
            if isinstance(children, str)
            else len(children) if isinstance(children, list) else None
        )
        return {
            "parameter_names": parameter_names,
            "media_type": parameters.get("media_type"),
            "is_carousel_item": parameters.get("is_carousel_item"),
            "children_count": children_count,
            "caption_present": bool(parameters.get("caption")),
            "image_url_present": isinstance(image_url, str) and bool(image_url),
            "image_url_scheme": parsed_image_url.scheme if parsed_image_url else None,
            "image_url_host": parsed_image_url.hostname if parsed_image_url else None,
            "video_url_present": bool(parameters.get("video_url")),
            "creation_id_present": bool(parameters.get("creation_id")),
            "null_parameter_names": sorted(
                key for key, value in parameters.items() if value is None
            ),
            "empty_parameter_names": sorted(
                key for key, value in parameters.items() if value == ""
            ),
        }

    @staticmethod
    def _emit(
        progress: InstagramProgressCallback | None,
        event: dict[str, Any],
    ) -> None:
        if progress is not None:
            progress(event)

    def _emit_failure(
        self,
        progress: InstagramProgressCallback | None,
        *,
        operation: str,
        error: MetaProviderError,
        request_shape: dict[str, Any],
        media_index: int | None = None,
        media_role: str | None = None,
    ) -> None:
        self._emit(progress, {
            "event": "operation_failed",
            "operation": operation,
            "http_method": "GET" if ".poll_" in operation else "POST",
            "media_index": media_index,
            "media_role": media_role,
            "request_shape": request_shape,
            "provider_error": error.diagnostic,
            "error_category": error.category.value,
        })


class ThreadsPublisher:
    def __init__(
        self,
        transport: MetaTransport,
        media: PublicMedia,
        sleep: Callable[[float], None] = time.sleep,
        poll_attempts: int = 20,
    ):
        self.transport = transport
        self.media = media
        self.sleep = sleep
        self.poll_attempts = poll_attempts

    def publish(
        self,
        campaign: Campaign,
        token: StoredToken,
        plan: PlatformPublishPlan,
        assets: list[PublishAsset],
        progress: Callable[[dict[str, object]], None] | None = None,
    ) -> PlatformResult:
        assets = assets_for_plan(plan, assets)
        base = f"https://graph.threads.net/{_threads_version()}"
        headers = {"authorization": f"Bearer {token.access_token}"}
        previous_post_id: str | None = None
        first_post_id: str | None = None
        first_container_id = ""
        posts = campaign.state.thread_posts

        for index, text in enumerate(posts):
            if index == 0 and len(assets) > 1:
                container_id = self._create_carousel(base, campaign, text, assets[:20], headers)
            elif index == 0 and assets:
                asset = assets[0]
                parameters = {
                    "media_type": asset.kind.upper(),
                    "text": text,
                    "video_url" if asset.kind == "video" else "image_url": self.media.url(
                        campaign.id,
                        asset.asset_id,
                    ),
                    "alt_text": campaign.state.items[0].title[:1000],
                }
                container_id = self._create(base, parameters, headers)
                self._poll(base, container_id, headers)
            else:
                parameters = {"media_type": "TEXT", "text": text}
                if previous_post_id:
                    parameters["reply_to_id"] = previous_post_id
                container_id = self._create(base, parameters, headers)
                self._poll(base, container_id, headers)
            if not first_container_id:
                first_container_id = container_id
            previous_post_id = self._publish_container(base, container_id, headers)
            if first_post_id is None:
                first_post_id = previous_post_id
            if progress:
                progress({
                    "event": "publish_succeeded",
                    "operation": "threads.publish_media",
                    "provider_media_id": previous_post_id,
                    "provider_container_id": container_id,
                })

        return PlatformResult(
            container_id=first_container_id,
            post_id=first_post_id or "",
        )

    def _publish_container(self, base: str, container_id: str, headers: dict[str, str]) -> str:
        published = self.transport.request(
            "POST",
            f"{base}/me/threads_publish",
            params={"creation_id": container_id},
            headers=headers,
        )
        post_id = published.get("id")
        if not isinstance(post_id, str) or not post_id.strip():
            raise MetaProviderError(PublishErrorCategory.PUBLISH_FAILED, ambiguous=True)
        return post_id

    def _create_carousel(
        self,
        base: str,
        campaign: Campaign,
        text: str,
        assets: list[PublishAsset],
        headers: dict[str, str],
    ) -> str:
        children: list[str] = []
        for index, asset in enumerate(assets):
            parameters = {
                "media_type": asset.kind.upper(),
                "is_carousel_item": "true",
                "video_url" if asset.kind == "video" else "image_url": self.media.url(
                    campaign.id,
                    asset.asset_id,
                ),
                "alt_text": campaign.state.items[min(index, len(campaign.state.items) - 1)].title[:1000],
            }
            child = self._create(base, parameters, headers)
            children.append(child)
            self._poll(base, child, headers)
        parent = self._create(
            base,
            {"media_type": "CAROUSEL", "children": ",".join(children), "text": text},
            headers,
        )
        self._poll(base, parent, headers)
        return parent

    def _create(
        self,
        base: str,
        parameters: dict[str, str],
        headers: dict[str, str],
    ) -> str:
        try:
            response = self.transport.request(
                "POST",
                f"{base}/me/threads",
                params=parameters,
                headers=headers,
            )
        except MetaProviderError as error:
            if error.category is PublishErrorCategory.PUBLISH_FAILED:
                raise MetaProviderError(PublishErrorCategory.MEDIA_UPLOAD_FAILED) from error
            raise
        container_id = str(response.get("id", ""))
        if not container_id:
            raise MetaProviderError(PublishErrorCategory.MEDIA_UPLOAD_FAILED)
        return container_id

    def _poll(
        self,
        base: str,
        container_id: str,
        headers: dict[str, str],
    ) -> None:
        for attempt in range(self.poll_attempts):
            response = self.transport.request(
                "GET",
                f"{base}/{container_id}",
                params={"fields": "status,error_message"},
                headers=headers,
            )
            status = str(response.get("status", "")).upper()
            if status in {"FINISHED", "PUBLISHED"}:
                return
            if status in {"ERROR", "EXPIRED"}:
                raise MetaProviderError(PublishErrorCategory.MEDIA_UPLOAD_FAILED)
            if attempt + 1 < self.poll_attempts:
                self.sleep(3)
        raise MetaProviderError(PublishErrorCategory.MEDIA_NOT_READY)
