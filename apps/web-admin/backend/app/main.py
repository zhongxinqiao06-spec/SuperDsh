"""新管理端应用装配，唯一所有者负责数据库、资源和 DSH 生命周期。"""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse, Response

from app.api.body_limit import BodyLimitMiddleware
from app.api.compatibility import CompatibilityCatalog, CompatibilityMiddleware
from app.api.static import static_router
from app.build_metadata import read_build_info
from app.infrastructure.configuration import Settings
from app.infrastructure.crypto import CredentialCipher, PasswordSecurity
from app.infrastructure.database import Database
from app.infrastructure.errors import DomainError
from app.infrastructure.logging import configure_logging
from app.infrastructure.schema_readiness import require_current_schema
from app.infrastructure.schema_validation import JsonSchemaValidator
from app.modules.agents.controller.agent_controller import router as agent_router
from app.modules.agents.entity.vo.agent_vo import AssetInput
from app.modules.agents.service.agent_service import AgentService
from app.modules.agents.service.package_service import ExamplePackageService
from app.modules.billing.controller.cards import router as billing_cards_router
from app.modules.billing.controller.catalog import router as billing_catalog_router
from app.modules.billing.controller.operations import router as billing_operations_router
from app.modules.billing.controller.pricing import router as billing_pricing_router
from app.modules.billing.controller.routes import router as billing_router
from app.modules.billing.dao.membership_dao import MembershipRepository
from app.modules.billing.service.catalog_service import CatalogManagement
from app.modules.billing.service.change_service import PlanChanges
from app.modules.billing.service.membership_service import MembershipService
from app.modules.billing.service.operations_service import BillingOperations
from app.modules.billing.service.pricing_service import PricingManagement
from app.modules.billing.service.quote_service import QuoteService
from app.modules.conversations.controller.attachment_controller import router as attachment_router
from app.modules.conversations.controller.conversation_controller import (
    router as conversation_router,
)
from app.modules.conversations.controller.stream_controller import router as stream_router
from app.modules.conversations.service.conversation_service import ConversationService
from app.modules.devices.controller.device_controller import router as device_router
from app.modules.devices.controller.operation_controller import router as device_operation_router
from app.modules.devices.controller.terminal_controller import router as terminal_router
from app.modules.devices.service.device_service import DeviceService
from app.modules.extensions.controller.extension_controller import router as extension_router
from app.modules.extensions.service.extension_service import ExtensionService
from app.modules.files.controller.file_controller import router as file_router
from app.modules.files.service.file_service import FileService
from app.modules.identity.controller.account_controller import router as account_router
from app.modules.identity.controller.oauth import router as oauth_router
from app.modules.identity.controller.routes import refresh_cookie
from app.modules.identity.controller.routes import router as identity_router
from app.modules.identity.dao.account_dao import SqlAccountRepository
from app.modules.identity.dao.oauth import SqlOAuthRepository
from app.modules.identity.dao.repository import SqlIdentityRepository
from app.modules.identity.entity.bo.models import Account
from app.modules.identity.service.account_service import AccountFlows
from app.modules.identity.service.erasure_cleanup import ErasureCleanup
from app.modules.identity.service.identity import IdentityService
from app.modules.identity.service.management import AccountManagement
from app.modules.identity.service.oauth import OAuthService
from app.modules.identity.service.registration_ses import TencentRegistrationMail
from app.modules.knowledge.controller.knowledge_controller import router as knowledge_router
from app.modules.knowledge.service.knowledge_service import KnowledgeOptions, KnowledgeService
from app.modules.management.controller.system_controller import router as system_router
from app.modules.management.dao.system_dao import SqlManagementRepository
from app.modules.management.service.system_service import SystemManagement
from app.modules.models.controller.model_controller import router as model_router
from app.modules.models.controller.proxy_controller import router as proxy_router
from app.modules.models.service.configuration_service import ConfigurationService
from app.modules.models.service.model_operation_service import ModelOperationService
from app.modules.models.service.model_service import ModelService
from app.modules.models.service.proxy_service import ModelProxyService
from app.modules.models.service.reference_analysis_service import ReferenceAnalysisService
from app.modules.models.service.startup_service import StartupModelService
from app.modules.models.service.tool_binding_service import ToolModelBindingService
from app.modules.navigation.controller.routes import router as navigation_router
from app.modules.navigation.dao.repository import SqlNavigationRepository
from app.modules.navigation.service.catalogs import product_catalogs
from app.modules.navigation.service.navigation import NavigationService
from app.modules.resources.controller.router import router as resources_router
from app.modules.resources.dao.repository import SqlResourceRepository
from app.modules.resources.service.resources import ResourceService
from app.modules.runtime.controller.router import router as runtime_router
from app.modules.runtime.service.factory import create_runtime
from app.modules.runtime.service.runtime import RuntimeService
from app.modules.skills.controller.office_controller import router as office_deliverable_router
from app.modules.skills.controller.run_controller import router as skill_run_router
from app.modules.skills.controller.skill_controller import router as skill_router
from app.modules.skills.dao.repository import SqlRunRepository
from app.modules.skills.service.agent_execution_service import AgentExecutionService
from app.modules.skills.service.evidence import EvidenceService
from app.modules.skills.service.management_service import SkillManagementService
from app.modules.skills.service.office_chat_service import OFFICE_AGENT, OfficeChatService
from app.modules.skills.service.runs import SkillRunService
from app.modules.studio.controller.chat_creation_controller import router as studio_chat_router
from app.modules.studio.controller.director_context_controller import (
    router as director_context_router,
)
from app.modules.studio.controller.preparation_controller import router as studio_preparation_router
from app.modules.studio.controller.production_controller import router as studio_production_router
from app.modules.studio.controller.quick_controller import router as studio_quick_router
from app.modules.studio.controller.series_controller import router as studio_series_router
from app.modules.studio.controller.studio_controller import router as studio_router
from app.modules.studio.service.chat_creation_service import ChatCreationService
from app.modules.studio.service.chat_delivery_service import ChatDeliveryService
from app.modules.studio.service.chat_model_service import ChatModelService
from app.modules.studio.service.chat_tool_service import CHAT_AGENT_KEY
from app.modules.studio.service.chat_work_service import ChatWorkService
from app.modules.studio.service.director_context_service import DirectorContextService
from app.modules.studio.service.media_jobs import MediaJobs
from app.modules.studio.service.studio_agent import StudioAgent
from app.modules.studio.service.studio_service import StudioService
from app.workers.processes import ProcessWorkers
from toolkits.office.examples import prepare as prepare_examples
from toolkits.office.multimodal import MultimodalService
from toolkits.office.multimodal_tool import MultimodalTool
from toolkits.office.native_renderer import bundled_manifest
from toolkits.office.preview import PreviewService
from toolkits.office.service import OfficeService
from toolkits.office.sources import SourceResolver


@dataclass
class Services:
    """显式装配公开 service，controller 不直接读取 DAO 或 ORM。"""

    identity: IdentityService
    management: AccountManagement
    oauth: OAuthService
    navigation: NavigationService
    resources: ResourceService
    skills: SkillRunService
    evidence: EvidenceService
    accounts: AccountFlows
    billing: MembershipService
    billing_operations: BillingOperations
    plan_changes: PlanChanges
    catalog_management: CatalogManagement
    pricing: PricingManagement
    quotes: QuoteService
    system: SystemManagement
    models: ModelService
    model_configurations: ConfigurationService
    agents: AgentService
    knowledge: KnowledgeService
    files: FileService
    devices: DeviceService
    conversations: ConversationService
    extensions: ExtensionService
    skill_management: SkillManagementService
    model_proxy: ModelProxyService
    office_previews: PreviewService
    studio: StudioService
    studio_agent: StudioAgent
    media_jobs: MediaJobs
    director_context: DirectorContextService
    agent_execution: AgentExecutionService | None = None
    runtime: RuntimeService | None = None
    studio_chat: ChatCreationService | None = None
    office_chat: OfficeChatService | None = None
    chat_delivery: ChatDeliveryService | None = None
    chat_works: ChatWorkService | None = None


def create_app(settings: Settings | None = None) -> FastAPI:
    """创建单 worker 应用；真实启动与退出由 lifespan 控制。"""
    settings = settings or Settings()
    build = read_build_info()
    logger = configure_logging()
    database = Database(settings.database_url)
    redis: Redis = Redis.from_url(settings.redis_url, socket_connect_timeout=5, socket_timeout=5)
    security = PasswordSecurity(settings.secret.get_secret_value())

    async def confirmation_attempt(user_id: str) -> None:
        """按账号原子限制短时间内的密钥密码复核，所有进程共用计数。"""
        count = await redis.execute_command(
            "EVAL",
            "local n=redis.call('INCR',KEYS[1]); if n==1 then redis.call('EXPIRE',KEYS[1],60) end; return n",
            1,
            "model-key-confirm:" + user_id,
        )
        if int(count) > 12:
            raise DomainError(429, "密码确认过于频繁，请稍后重试")

    identity_repository = SqlIdentityRepository(database)
    identity = IdentityService(
        identity_repository,
        security,
        settings.setup_token.get_secret_value(),
        datetime.fromisoformat(settings.setup_token_expires_at)
        if settings.setup_token_expires_at
        else None,
        confirmation_attempt=confirmation_attempt,
    )
    resource_catalog = json.loads(
        (Path(__file__).parents[1] / "resources" / "navigation.json").read_text(encoding="utf-8")
    )
    navigation = NavigationService(
        SqlNavigationRepository(database),
        product_catalogs(resource_catalog),
        resource_catalog["icons"],
        identity.role_choices,
        identity.product_role_ids,
        json.loads(
            (Path(__file__).parents[1] / "resources/navigation-upgrade.json").read_text(
                encoding="utf-8"
            )
        ),
    )
    validator = JsonSchemaValidator()
    cipher = CredentialCipher(settings.encryption_key.get_secret_value())
    extensions = ExtensionService(
        database,
        cipher,
        settings.data_dir / "extensions",
        Path(__file__).parents[1] / "resources/extensions/builtin-office.json",
        settings.provider_allowed_origins,
        identity.audit,
    )
    resources = ResourceService(
        SqlResourceRepository(database),
        cipher,
        validator,
        json.loads(
            (Path(__file__).parents[1] / "resources" / "default-package.json").read_text(
                encoding="utf-8"
            )
        ),
        {
            name: json.loads(
                (Path(__file__).parents[2] / "contracts" / (name + ".schema.json")).read_text(
                    encoding="utf-8"
                )
            )
            for name in ("SkillProgram", "ExtensionManifest")
        },
        extensions,
    )
    adapter = None
    if settings.use_langgraph:
        from app.workflows.references import LangGraphReferences

        adapter = LangGraphReferences()
    skills = SkillRunService(SqlRunRepository(database), resources, validator, adapter)
    system = SystemManagement(
        SqlManagementRepository(database),
        identity,
        cipher,
        settings.public_origin,
        settings.database_url,
        build,
    )
    system.allowed_origins = tuple(settings.allowed_origins)
    accounts = AccountFlows(
        SqlAccountRepository(database),
        identity,
        system,
        security,
        registration_sender=TencentRegistrationMail.from_file(settings.registration_ses_file),
    )
    models = ModelService(
        database,
        cipher,
        settings.provider_allowed_origins,
        identity.audit,
        product_roles=identity.product_role_ids,
    )
    model_configurations = ConfigurationService(
        database,
        cipher,
        models.transport,
        identity.role_exists,
        identity.audit,
        product_roles=identity.product_role_ids,
        aliyun_quota_file=settings.data_dir.parent / "config" / "aliyun-token-plan.json",
    )
    resources.tool_binding_resolver = ToolModelBindingService(model_configurations).freeze
    resources.dedicated_agents = (CHAT_AGENT_KEY, OFFICE_AGENT)
    files = FileService(database, settings.data_dir, cipher)
    agents = AgentService(database, resources, files, identity.audit)
    resources.asset_validator = agents.assets.validate_references
    knowledge = KnowledgeService(
        database,
        resources,
        agents,
        cipher,
        KnowledgeOptions(
            settings.data_dir / "embedding",
            settings.qdrant_url,
            settings.qdrant_api_key.get_secret_value(),
            ",".join(
                filter(None, (settings.provider_allowed_origins, settings.managed_ollama_origin))
            ),
            ",".join(
                filter(None, (settings.embedding_trusted_origins, settings.managed_ollama_origin))
            ),
        ),
        identity.audit,
        identity.get_account,
    )
    devices = DeviceService(
        database,
        lambda: services.runtime,
        settings.runtime_state_root or settings.data_dir / "runtime",
        identity,
        cipher,
        settings.secret.get_secret_value(),
    )
    conversations = ConversationService(database, devices, files)
    conversations.agent_resolver = agents.resolve_binding

    async def dashboard_facts(
        account: Account, from_date: str, to_date: str, timezone: str
    ) -> dict[str, object]:
        """总览只组合各领域公开事实，不准备DSH、不读取对话正文或设备文件。"""
        results = await asyncio.gather(
            accounts.facts(account, from_date, to_date, timezone),
            devices.facts(account, from_date, to_date, timezone),
            conversations.facts(account, from_date, to_date, timezone),
        )
        combined: dict[str, object] = {}
        for result in results:
            combined.update(result)
        return combined

    system.facts_provider = dashboard_facts
    evidence = EvidenceService(SqlRunRepository(database), skills, settings.data_dir / "objects")
    evidence.files = files
    workers = ProcessWorkers(settings.data_dir / "workers")
    example_package = json.loads(
        (Path(__file__).parents[1] / "resources/office-examples.json").read_text(encoding="utf-8")
    )

    async def example_assets() -> dict[str, AssetInput]:
        """资料生成在独立工作进程，平台只注入配置包工厂。"""
        return await prepare_examples(workers, example_package)

    agents.examples = ExamplePackageService(
        database, resources, agents.assets, example_package, example_assets
    )
    office_previews = PreviewService(
        settings.data_dir / "office/preview",
        workers,
        settings.office_executable,
        settings.office_native_manifest or bundled_manifest(settings.repository_root),
    )
    studio = StudioService(database, files)
    resource_dir = Path(__file__).parents[1] / "resources"
    studio_manifest = json.loads(
        (resource_dir / "extensions/builtin-studio.json").read_text("utf-8")
    )
    studio_package = json.loads((resource_dir / "studio-package.json").read_text("utf-8"))
    text_manifest = json.loads(
        (resource_dir / "extensions/builtin-text-edit.json").read_text("utf-8")
    )
    text_package = json.loads((resource_dir / "text-edit-package.json").read_text("utf-8"))
    for resource in text_package["resources"]:
        if "implementation" in resource:
            resource["implementation"]["version"] = text_manifest["version"]
    for resource in studio_package["resources"]:
        if "implementation" in resource:
            resource["implementation"]["version"] = studio_manifest["version"]
    resources.presets.register(studio_package, "director", studio_manifest)
    media_jobs = MediaJobs(
        studio, model_configurations, identity, cipher, settings.data_dir / "studio/media"
    )
    studio_agent = StudioAgent(
        studio, conversations, resources, studio_package, media_jobs, text_package
    )
    services = Services(
        identity,
        AccountManagement(identity_repository, security),
        OAuthService(SqlOAuthRepository(database), identity),
        navigation,
        resources,
        skills,
        evidence,
        accounts,
        MembershipService(MembershipRepository(database)),
        BillingOperations(database),
        PlanChanges(database),
        CatalogManagement(database),
        PricingManagement(database),
        QuoteService(database),
        system,
        models,
        model_configurations,
        agents,
        knowledge,
        files,
        devices,
        conversations,
        extensions,
        SkillManagementService(resources, agents.assets, extensions),
        ModelProxyService(models, identity, devices),
        office_previews,
        studio,
        studio_agent,
        media_jobs,
        DirectorContextService(
            studio,
            ReferenceAnalysisService(
                model_configurations, ModelOperationService(database, cipher), identity
            ),
        ),
    )

    def current_runtime() -> RuntimeService:
        """只有生命周期已取得监督器所有权后才能装配用户执行资源。"""
        if services.runtime is None:
            raise DomainError(503, "执行监督器尚未启动")
        return services.runtime

    agent_execution = AgentExecutionService(
        database,
        identity,
        resources,
        extensions,
        skills,
        evidence,
        conversations,
        current_runtime,
        settings.secret.get_secret_value(),
        knowledge=knowledge,
    )
    services.agent_execution = agent_execution
    conversations.prepare_agent = agent_execution.binding.prepare
    conversations.binding_guard = agent_execution.assert_binding_idle
    office_sources = SourceResolver(agents.assets, conversations, evidence)
    office = OfficeService(
        office_sources,
        evidence,
        knowledge,
        workers,
        office_previews,
        settings.data_dir / "office/staging",
    )
    office.multimodal = MultimodalTool(
        MultimodalService(
            model_configurations,
            ModelOperationService(database, cipher),
            identity.get_account,
            conversations.get_session,
            office.save_image,
        ),
        office_sources,
    )
    extensions.register_builtin(extensions.builtin, office.execute)
    extensions.register_builtin(studio_manifest, studio_agent.execute)
    extensions.register_builtin(text_manifest, studio_agent.execute)
    catalog = CompatibilityCatalog(settings.compatibility_path)
    closing = False
    erasure_cleanup = ErasureCleanup(
        database,
        files,
        devices,
        knowledge.qdrant,
        settings.data_dir,
        settings.runtime_state_root or settings.data_dir / "runtime",
    )

    async def prepare_workspace(owner: str) -> None:
        """显式准备时持久化设备及唯一受管项目；只读页面不触发创建或启动。"""
        await devices.ensure_native(owner)
        await conversations.projects.ensure_native(owner)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        nonlocal closing
        cleanup_task = None
        try:
            await database.ready()
            await require_current_schema(database)
            await redis.ping()
            services.runtime = await create_runtime(
                settings, database, identity, services.model_proxy, agent_execution.callback
            )
            services.runtime.on_prepare = prepare_workspace
            await identity.initialize()
            await identity.initialize_admin(
                settings.initial_admin_username,
                settings.initial_admin_password.get_secret_value(),
                settings.initial_admin_display_name,
            )
            await StartupModelService(database, cipher, identity.role_exists).initialize(
                settings.model_defaults_file
            )
            chat_manifest = json.loads(
                (resource_dir / "extensions/builtin-studio-chat.json").read_text("utf-8")
            )
            # 装配只提供执行能力。模型、授权和预置发布版本在实际请求时读取，启动时没有模型也能后续开通。
            services.chat_works = ChatWorkService(database, files)
            services.studio_chat = ChatCreationService(
                services.runtime,
                model_configurations,
                conversations,
                resources,
                extensions,
                agent_execution.binding,
                evidence,
                workers,
                services.chat_works,
                agent_execution.tools,
            )
            resources.presets.register(
                services.studio_chat.package,
                "creator",
                chat_manifest,
                available=services.studio_chat.models.available,
            )
            services.chat_delivery = ChatDeliveryService(services.studio_chat)
            services.model_proxy.request_policy = services.studio_chat.models.request_policy
            media_jobs.chat_renders = services.studio_chat.renders
            agent_execution.binding.preset_filter = services.studio_chat.tools.preset_for
            services.office_chat = OfficeChatService(
                ChatModelService(model_configurations, services.runtime, product="office"),
                resources,
                conversations,
                office_previews,
                services.studio_chat.policy,
            )
            conversations.operation_policy = services.office_chat.policy
            await navigation.initialize()
            await files.initialize()
            # 先装配内置工具、身份及文件服务，再准备管理资源。重复启动只复用账号已有版本。
            for manager in await identity.resource_managers("entertainment"):
                await resources.initialize_management(manager)
            await devices.operations.initialize()
            await knowledge.initialize(settings.embedding_default)
            await skills.recover()
            media_jobs.start()
            cleanup_task = asyncio.create_task(erasure_cleanup.run(services.runtime))
            yield
        finally:
            closing = True
            if cleanup_task:
                cleanup_task.cancel()
                await asyncio.gather(cleanup_task, return_exceptions=True)
            try:
                await media_jobs.close()
                await devices.close()
                await devices.operations.close()
                if services.runtime is not None:
                    await services.runtime.close()
            finally:
                await workers.close()
                await redis.aclose()
                await database.close()

    app = FastAPI(title="SuperDsh Web Admin", version=str(build["version"]), lifespan=lifespan)
    app.state.erasure_cleanup = erasure_cleanup
    instance_id = str(uuid4())
    app.state.settings, app.state.services, app.state.database, app.state.compatibility = (
        settings,
        services,
        database,
        catalog,
    )
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(CompatibilityMiddleware, catalog=catalog)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-Request-ID",
            "If-Match",
            "Range",
            "Idempotency-Key",
        ],
        expose_headers=[
            "X-Request-ID",
            "ETag",
            "Content-Disposition",
            "Content-Range",
            "Accept-Ranges",
        ],
    )

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.request_id = str(uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["Cache-Control"] = "no-store"
        if response.status_code in {204, 304}:
            # 无响应体状态不声明 JSON 媒体类型，保持原生客户端的空响应契约。
            for header in ("Content-Type", "Content-Length"):
                if header in response.headers:
                    del response.headers[header]
        return response

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, error: DomainError) -> JSONResponse:
        response = JSONResponse(
            {
                "detail": error.detail,
                **({"code": error.code} if error.code else {}),
                **({"context": error.context} if error.context else {}),
            },
            status_code=error.status,
            headers={"Retry-After": str(error.retry_after)}
            if error.retry_after is not None
            else None,
        )
        if request.scope["path"] == "/api/auth/refresh" and error.status == 401:
            refresh_cookie(request, response)
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, error: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": "invalid request parameters"}, status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
        """框架未匹配入口也保持平台错误信封，不返回另一套大小写文案。"""
        detail = (
            "not found"
            if error.status_code == 404 and error.detail == "Not Found"
            else error.detail
        )
        return JSONResponse(
            {"detail": detail}, status_code=error.status_code, headers=error.headers
        )

    @app.exception_handler(IntegrityError)
    async def conflict(request: Request, error: IntegrityError) -> JSONResponse:
        return JSONResponse(
            {"detail": "record conflicts with existing data", "code": "conflict"}, status_code=409
        )

    from app.integrations.dsh.protocol import RuntimeFailure

    @app.exception_handler(RuntimeFailure)
    async def runtime_error(request: Request, error: RuntimeFailure) -> JSONResponse:
        return JSONResponse({"detail": str(error), "code": error.code}, status_code=error.status)

    @app.exception_handler(Exception)
    async def unknown_error(request: Request, error: Exception) -> JSONResponse:
        logger.error(
            "request.failed",
            extra={
                "request_id": getattr(request.state, "request_id", ""),
                "code": type(error).__name__,
            },
        )
        return JSONResponse({"detail": "internal server error"}, status_code=500)

    @app.get("/api/health/live")
    @app.get("/api/health")
    async def live() -> dict[str, object]:
        return {
            "status": "ok",
            "version": build["version"],
            "serverTime": datetime.now(UTC).isoformat(),
        }

    @app.get("/api/health/ready")
    @app.get("/health/ready", include_in_schema=False)
    async def ready() -> JSONResponse:
        database_ready = redis_ready = False
        schema_version: str | None = None
        try:
            database_ready = await database.ready()
            schema_version = await database.schema_version()
        except Exception:
            database_ready = False
        try:
            redis_ready = bool(await redis.ping())
        except Exception:
            pass
        runtime_ready = services.runtime is not None and await services.runtime.is_ready()
        healthy = database_ready and redis_ready and runtime_ready and not closing
        return JSONResponse(
            {
                "status": "ready" if healthy else "not_ready",
                "checks": {
                    "database": {
                        "status": "ok" if database_ready else "error",
                        "schemaVersion": schema_version,
                    },
                    "redis": {"status": "ok" if redis_ready else "error"},
                    "realtime": {"status": "ok" if runtime_ready and not closing else "error"},
                },
                "instanceId": instance_id,
                "serverTime": datetime.now(UTC).isoformat(),
            },
            status_code=200 if healthy else 503,
        )

    for router in (
        studio_router,
        studio_chat_router,
        studio_quick_router,
        studio_series_router,
        director_context_router,
        studio_preparation_router,
        studio_production_router,
        identity_router,
        oauth_router,
        navigation_router,
        resources_router,
        runtime_router,
        account_router,
        billing_router,
        billing_cards_router,
        billing_operations_router,
        billing_catalog_router,
        billing_pricing_router,
        system_router,
        model_router,
        agent_router,
        knowledge_router,
        file_router,
        device_router,
        extension_router,
        skill_router,
        skill_run_router,
        office_deliverable_router,
        proxy_router,
        conversation_router,
        attachment_router,
        stream_router,
        terminal_router,
        device_operation_router,
    ):
        app.include_router(router, prefix="/api")
    app.state.workers = workers
    catalog.validate_targets(app.routes)
    if settings.static_dir is not None:
        app.include_router(static_router(settings.static_dir))
    return app
