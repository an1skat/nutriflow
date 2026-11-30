import asyncio
import re
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from datetime import date as Date
from typing import Any

from beanie import PydanticObjectId
from beanie.odm.utils.dump import get_dict
from fastapi import UploadFile
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.config import get_settings
from app.db.mongo import get_mongo_client
from app.modules.auth.service import user_has_permissions
from app.modules.identity.models import AdminPermission, School, User, UserRole
from app.modules.menus import day_closure
from app.modules.menus.day_closure import _known_service_date
from app.modules.menus.day_closure import (
    _resolve_auto_close_service_date as _resolve_auto_close_service_date,
)
from app.modules.menus.day_closure import (
    close_due_weekly_menu_days as close_due_weekly_menu_days,
)
from app.modules.menus.day_closure import (
    close_weekly_menu_day as close_weekly_menu_day,
)
from app.modules.menus.day_closure import (
    list_current_week_closed_days as list_current_week_closed_days,
)
from app.modules.menus.day_closure import (
    reopen_weekly_menu_day as reopen_weekly_menu_day,
)
from app.modules.menus.errors import (
    AssignmentConflictError,
    MenuAccessDeniedError,
    MenuImportError,
    MenuNotFoundError,
    MenuValidationError,
    MenuVersionConflictError,
)
from app.modules.menus.import_references import hydrate_preview_references
from app.modules.menus.models import (
    DailyMenu,
    DailyMenuItem,
    MealType,
    MenuChangeRequest,
    MenuChangeRequestStatus,
    MenuFieldChange,
    MenuImportDiagnostic,
    MenuImportDiagnosticLevel,
    MenuImportPreviewSession,
    MenuItemServingCount,
    MenuNutrition,
    MenuPortion,
    Weekday,
    WeeklyMenu,
    WeeklyMenuStatus,
)
from app.modules.menus.reference_resolver import (
    MenuReferenceError,
    PortionResolutionPolicy,
    resolve_menu_item_references,
)
from app.modules.menus.schemas import (
    AssignmentExpectation,
    CreateWeeklyMenuRequest,
    DailyMenuItemPayload,
    DailyMenuPayload,
    MenuItemServingCountPayload,
    MenuPortionPayload,
    PublishWeeklyMenuRequest,
    PublishWeeklyMenuResponse,
    UpdateWeeklyMenuRequest,
    WeeklyMenuImportCommitResponse,
    WeeklyMenuImportDiagnosticResponse,
    WeeklyMenuImportPreviewItemResponse,
    WeeklyMenuImportPreviewResponse,
    WeeklyMenuResponse,
)
from app.modules.menus.xlsx import (
    ParsedWeeklyMenuPreview,
    XlsxMenuError,
    build_export_workbook,
    build_template_workbook,
)
from app.modules.menus.xlsx import (
    preview_weekly_menu_workbook as preview_xlsx_weekly_menu_workbook,
)


async def list_weekly_menus(
    current_user: User,
    *,
    offset: int,
    limit: int,
    school_id: PydanticObjectId | None = None,
    source_menu_id: PydanticObjectId | None = None,
    template_only: bool = False,
    instances_only: bool = False,
    status: WeeklyMenuStatus | None = None,
    meal_type: MealType | None = None,
) -> tuple[list[WeeklyMenu], int]:
    if instances_only and (template_only or current_user.role == UserRole.SCHOOL_USER):
        return [], 0
    filters: dict[str, Any] = {}

    if current_user.role == UserRole.SCHOOL_USER:
        filters["school_id"] = current_user.school_id
    elif current_user.role == UserRole.ADMIN:
        await _ensure_menu_permission(current_user)

        if template_only:
            filters["school_id"] = None
            filters["created_by"] = current_user.id
        elif school_id is not None:
            await _ensure_admin_school_access(current_user, school_id)
            filters["school_id"] = school_id
        else:
            owned_school_ids = await _get_admin_school_ids(current_user)
            filters["$or"] = [
                {"school_id": {"$in": owned_school_ids}},
                {"school_id": None, "created_by": current_user.id},
            ]
    elif current_user.role == UserRole.TECHNOLOGIST:
        await _ensure_menu_permission(current_user)
        if template_only:
            filters["school_id"] = None
        elif school_id is not None:
            filters["school_id"] = school_id
    elif template_only:
        filters["school_id"] = None
    elif school_id is not None:
        filters["school_id"] = school_id

    if source_menu_id is not None:
        filters["source_menu_id"] = source_menu_id
    if template_only:
        filters["cycle_template_id"] = None
    if instances_only:
        filters["school_id"] = None
        filters["cycle_template_id"] = {"$type": "objectId"}

    if status is not None:
        filters["status"] = status.value
    else:
        filters["status"] = {
            "$nin": [
                WeeklyMenuStatus.ARCHIVED.value,
                WeeklyMenuStatus.REVOKED.value,
            ]
        }
    if current_user.role == UserRole.SCHOOL_USER:
        if status is None:
            filters["status"] = WeeklyMenuStatus.PUBLISHED.value
        elif status not in {WeeklyMenuStatus.PUBLISHED, WeeklyMenuStatus.ARCHIVED}:
            return [], 0
    if meal_type is not None:
        filters["meal_type"] = meal_type.value

    cursor = WeeklyMenu.find(filters)
    total = await cursor.count()
    items = await cursor.sort("-created_at").skip(offset).limit(limit).to_list()
    return items, total


async def get_weekly_menu(
    menu_id: PydanticObjectId,
    current_user: User,
) -> WeeklyMenu:
    menu = await WeeklyMenu.get(menu_id)

    if menu is None:
        raise MenuNotFoundError("Weekly menu not found")

    await _authorize_menu_access(menu, current_user)
    return menu


async def create_weekly_menu(
    data: CreateWeeklyMenuRequest,
    *,
    current_user: User,
    portion_policy: PortionResolutionPolicy = PortionResolutionPolicy.EXPLICIT_OUTPUT,
) -> WeeklyMenu:
    await _ensure_menu_permission(current_user)

    if data.school_id is not None:
        await _get_active_school_for_user(data.school_id, current_user)

    now = datetime.now(UTC)
    menu = WeeklyMenu(
        title=data.title,
        school_id=data.school_id,
        meal_type=data.meal_type,
        cycle_week=data.cycle_week,
        starts_on=data.starts_on,
        ends_on=data.ends_on,
        days=await _to_daily_menus(data.days, policy=portion_policy),
        notes=data.notes,
        source_file_name=data.source_file_name,
        source_sheet_name=data.source_sheet_name,
        created_by=current_user.id,
        updated_by=current_user.id,
        created_at=now,
        updated_at=now,
    )
    _validate_calendar_dates(menu)
    try:
        await menu.insert()
    except DuplicateKeyError as exc:
        raise MenuVersionConflictError("На цей тиждень уже призначено меню") from exc
    return menu


async def update_weekly_menu(
    menu_id: PydanticObjectId,
    data: UpdateWeeklyMenuRequest,
    current_user: User,
) -> tuple[WeeklyMenu, PydanticObjectId | None]:
    menu = await get_weekly_menu(menu_id, current_user)
    if menu.revision != data.revision:
        raise MenuVersionConflictError("Weekly menu was changed by another user")
    previous_days = deepcopy(menu.days)
    converted_days: list[DailyMenu] | None = None

    if current_user.role == UserRole.TECHNOLOGIST and menu.school_id is not None:
        raise MenuAccessDeniedError("Technologists cannot modify school menu copies")

    school_copy_admin = (
        current_user.role in {UserRole.ADMIN, UserRole.OWNER} and menu.school_id is not None
    )
    active_school: School | None = None
    if school_copy_admin:
        active_school = await _get_active_school_for_user(menu.school_id, current_user)
    if current_user.role == UserRole.SCHOOL_USER or school_copy_admin:
        if menu.status != WeeklyMenuStatus.PUBLISHED:
            raise MenuAccessDeniedError("Menu access denied")
        if data.model_fields_set - {"days", "revision"}:
            raise MenuAccessDeniedError("School users can only update daily menu data")
        if "days" in data.model_fields_set:
            submitted = {day.weekday: day for day in data.days or []}
            _ensure_closed_days_are_unchanged(previous_days, data.days or [])
            _ensure_school_menu_shape_is_stable(menu, data.days or [])
            if school_copy_admin:
                today = day_closure._today_in_school_timezone()
                for day in previous_days:
                    if _day_content_dump(day) == _day_content_dump(submitted[day.weekday]):
                        continue
                    service_date = _known_service_date(menu, day)
                    if service_date is None or service_date > today:
                        raise MenuValidationError("Future daily menus cannot be edited")
            preserved_days = {
                day.weekday: day
                for day in previous_days
                if day.closed_at is not None
                or (
                    school_copy_admin
                    and _day_content_dump(day) == _day_content_dump(submitted[day.weekday])
                )
            }
            open_days = [day for day in data.days or [] if day.weekday not in preserved_days]
            await _ensure_school_servings_belong_to_school(
                menu.school_id,
                open_days,
                school=active_school,
            )
            converted_days = await _to_daily_menus(open_days, previous_days=previous_days)
            previous_items_by_id = {item.id: item for day in previous_days for item in day.items}
            for day in converted_days:
                for item in day.items:
                    if item.id in previous_items_by_id:
                        prev = previous_items_by_id[item.id]
                        item.is_school_added = prev.is_school_added
                        if _school_dish_override(item, prev):
                            item.is_school_customized = True
                        else:
                            item.is_school_customized = prev.is_school_customized
                    else:
                        item.is_school_added = True
                        item.is_school_customized = False
            # Closed snapshots are authoritative; never resolve their references again.
            converted_days.extend(preserved_days.values())
            converted_days.sort(key=lambda day: list(Weekday).index(day.weekday))
            _copy_day_close_metadata(previous_days, converted_days)
    elif "days" in data.model_fields_set:
        converted_days = await _to_daily_menus(data.days or [], previous_days=previous_days)
        if menu.school_id is None and menu.source_menu_id is None:
            for day in converted_days:
                for item in day.items:
                    item.is_school_added = False
                    item.is_school_customized = False

    if "title" in data.model_fields_set:
        menu.title = data.title
    if "meal_type" in data.model_fields_set:
        menu.meal_type = data.meal_type
    if "cycle_week" in data.model_fields_set:
        menu.cycle_week = data.cycle_week
    if "starts_on" in data.model_fields_set:
        menu.starts_on = data.starts_on
    if "ends_on" in data.model_fields_set:
        menu.ends_on = data.ends_on
    if "days" in data.model_fields_set:
        menu.days = converted_days or []
    if "notes" in data.model_fields_set:
        menu.notes = data.notes

    menu.updated_by = current_user.id
    menu.updated_at = datetime.now(UTC)

    change_request: MenuChangeRequest | None = None
    if current_user.role == UserRole.SCHOOL_USER and "days" in data.model_fields_set:
        changes = _collect_school_dish_changes(previous_days, menu.days)
        if changes:
            change_request = _build_menu_change_request(menu, current_user, changes)

    if (
        change_request is None
        and current_user.role != UserRole.SCHOOL_USER
        and menu.school_id is None
        and menu.source_menu_id is None
    ):
        await _save_template_and_propagate(menu, current_user, data.revision, previous_days)
    elif change_request is None:
        await _replace_weekly_menu_if_current(menu, data.revision)
    else:

        async def save_menu_and_request(session: Any) -> None:
            await _replace_weekly_menu_if_current(menu, data.revision, session=session)
            await change_request.insert(session=session)

        async with get_mongo_client().start_session() as session:
            await session.with_transaction(save_menu_and_request)

    return menu, change_request.id if change_request is not None else None


async def list_menu_change_requests(
    current_user: User,
    *,
    offset: int,
    limit: int,
    status: MenuChangeRequestStatus | None = None,
    school_id: PydanticObjectId | None = None,
) -> tuple[list[tuple[MenuChangeRequest, str]], int]:
    _ensure_change_request_access(current_user)
    filters: dict[str, Any] = {}

    if status is not None:
        filters["status"] = status.value

    if current_user.role == UserRole.ADMIN:
        if school_id is not None:
            await _ensure_admin_school_access(current_user, school_id)
            filters["school_id"] = school_id
        else:
            filters["school_id"] = {"$in": await _get_admin_school_ids(current_user)}
    elif school_id is not None:
        filters["school_id"] = school_id

    query = MenuChangeRequest.find(filters)
    total = await query.count()
    requests = await query.sort("-created_at").skip(offset).limit(limit).to_list()

    school_ids = {request.school_id for request in requests}
    schools = await School.find({"_id": {"$in": list(school_ids)}}).to_list()
    school_names = {school.id: school.name for school in schools}

    return [
        (request, school_names.get(request.school_id, "Невідома школа")) for request in requests
    ], total


async def list_menu_change_request_schools(
    current_user: User,
    *,
    status: MenuChangeRequestStatus = MenuChangeRequestStatus.REVIEWED,
) -> list[School]:
    _ensure_change_request_access(current_user)

    school_ids = await MenuChangeRequest.get_pymongo_collection().distinct(
        "school_id",
        {"status": status.value},
    )
    filters: dict[str, Any] = {"_id": {"$in": school_ids}}

    if current_user.role == UserRole.ADMIN:
        filters["admin_owner_id"] = current_user.id

    schools = await School.find(filters).to_list()
    return sorted(schools, key=lambda school: school.name.casefold())


async def get_menu_change_request(
    request_id: PydanticObjectId,
    current_user: User,
) -> tuple[MenuChangeRequest, str]:
    _ensure_change_request_access(current_user)

    request = await MenuChangeRequest.get(request_id)
    if request is None:
        raise MenuNotFoundError("Menu change request not found")

    school = await School.get(request.school_id)
    if current_user.role == UserRole.ADMIN and (
        school is None or school.admin_owner_id != current_user.id
    ):
        raise MenuAccessDeniedError("School access denied")

    return request, school.name if school is not None else "Невідома школа"


async def mark_menu_change_request_reviewed(
    request_id: PydanticObjectId,
    current_user: User,
) -> tuple[MenuChangeRequest, str]:
    request, school_name = await get_menu_change_request(request_id, current_user)

    if request.status != MenuChangeRequestStatus.REVIEWED:
        now = datetime.now(UTC)
        request.status = MenuChangeRequestStatus.REVIEWED
        request.reviewed_by = current_user.id
        request.reviewed_at = now
        request.updated_at = now
        await request.save()

    return request, school_name


async def archive_weekly_menu(
    menu_id: PydanticObjectId,
    current_user: User,
) -> WeeklyMenu:
    await _ensure_menu_permission(current_user)
    menu = await get_weekly_menu(menu_id, current_user)

    if menu.school_id is not None:
        raise MenuValidationError("Only template weekly menus can be archived")

    if menu.status == WeeklyMenuStatus.ARCHIVED:
        return menu

    now = datetime.now(UTC)
    menu.archived_from_status = menu.status
    menu.status = WeeklyMenuStatus.ARCHIVED
    menu.updated_by = current_user.id
    menu.updated_at = now
    await menu.save()

    await WeeklyMenu.find(
        WeeklyMenu.source_menu_id == menu.id,
        WeeklyMenu.school_id != None,  # noqa: E711
        WeeklyMenu.status != WeeklyMenuStatus.REVOKED,
    ).update(
        {
            "$set": {
                "status": WeeklyMenuStatus.REVOKED.value,
                "revoked_at": now,
                "revoked_by": current_user.id,
                "revoke_reason": "source_archived",
                "updated_by": current_user.id,
                "updated_at": now,
            }
        }
    )
    return menu


async def restore_weekly_menu(
    menu_id: PydanticObjectId,
    current_user: User,
) -> WeeklyMenu:
    await _ensure_menu_permission(current_user)
    menu = await get_weekly_menu(menu_id, current_user)

    if menu.status != WeeklyMenuStatus.ARCHIVED:
        return menu

    restored_status = menu.archived_from_status
    if restored_status is None or restored_status == WeeklyMenuStatus.ARCHIVED:
        restored_status = (
            WeeklyMenuStatus.PUBLISHED if menu.published_at is not None else WeeklyMenuStatus.DRAFT
        )

    menu.status = restored_status
    menu.archived_from_status = None
    menu.updated_by = current_user.id
    menu.updated_at = datetime.now(UTC)
    await menu.save()
    return menu


async def delete_weekly_menu(
    menu_id: PydanticObjectId,
    current_user: User,
) -> None:
    await _ensure_menu_permission(current_user)
    menu = await get_weekly_menu(menu_id, current_user)

    if menu.school_id is not None:
        raise MenuValidationError("School archived weekly menus cannot be hard-deleted")
    if menu.status != WeeklyMenuStatus.ARCHIVED:
        raise MenuValidationError("Only archived weekly menus can be deleted")

    await menu.delete()


async def _revoke_copy(menu: WeeklyMenu, actor: User, reason: str, session: Any) -> WeeklyMenu:
    now = datetime.now(UTC)
    result = await WeeklyMenu.get_pymongo_collection().find_one_and_update(
        {
            "_id": menu.id,
            "status": menu.status.value,
            **(
                {"$or": [{"revision": 1}, {"revision": {"$exists": False}}]}
                if menu.revision == 1
                else {"revision": menu.revision}
            ),
        },
        {
            "$set": {
                "status": WeeklyMenuStatus.REVOKED.value,
                "revoked_at": now,
                "revoked_by": actor.id,
                "revoke_reason": reason,
                "updated_by": actor.id,
                "updated_at": now,
                "revision": menu.revision + 1,
            },
        },
        return_document=ReturnDocument.AFTER,
        session=session,
    )
    if result is None:
        raise MenuVersionConflictError("Weekly menu was changed by another user")
    return WeeklyMenu.model_validate(result)


async def revoke_weekly_menu(
    menu_id: PydanticObjectId,
    current_user: User,
    expected_revision: int | None = None,
) -> WeeklyMenu:
    await _ensure_menu_permission(current_user)

    async def cancel(session: Any) -> WeeklyMenu:
        menu = await WeeklyMenu.get(menu_id, session=session)
        if menu is None:
            raise MenuNotFoundError("Weekly menu not found")
        await _authorize_menu_access(menu, current_user)
        if menu.school_id is None:
            raise MenuValidationError("Only school menu copies can be revoked")
        if menu.status == WeeklyMenuStatus.REVOKED:
            return menu
        if expected_revision is not None:
            if menu.revision != expected_revision:
                raise MenuVersionConflictError("Weekly menu was changed by another user")
            if (
                menu.status != WeeklyMenuStatus.PUBLISHED
                or menu.source_menu_id is None
                or menu.starts_on is None
            ):
                raise MenuValidationError("Only published school assignments can be cancelled")
        return await _revoke_copy(menu, current_user, "manual", session)

    async with get_mongo_client().start_session() as session:
        return await session.with_transaction(cancel)


async def archive_school_weekly_menu(
    menu_id: PydanticObjectId,
    current_user: User,
) -> WeeklyMenu:
    if current_user.role != UserRole.SCHOOL_USER:
        raise MenuAccessDeniedError("Only schools can archive their own menus locally")

    menu = await WeeklyMenu.get(menu_id)
    if menu is None:
        raise MenuNotFoundError("Weekly menu not found")
    if menu.school_id != current_user.school_id:
        raise MenuAccessDeniedError("School access denied")
    if menu.status == WeeklyMenuStatus.REVOKED:
        raise MenuAccessDeniedError("Weekly menu is revoked")
    if menu.status == WeeklyMenuStatus.ARCHIVED:
        return menu

    menu.archived_from_status = menu.status
    menu.status = WeeklyMenuStatus.ARCHIVED
    menu.updated_by = current_user.id
    menu.updated_at = datetime.now(UTC)
    await menu.save()
    return menu


async def restore_school_weekly_menu(
    menu_id: PydanticObjectId,
    current_user: User,
) -> WeeklyMenu:
    if current_user.role != UserRole.SCHOOL_USER:
        raise MenuAccessDeniedError("Only schools can restore their own archived menus")

    menu = await WeeklyMenu.get(menu_id)
    if menu is None:
        raise MenuNotFoundError("Weekly menu not found")
    if menu.school_id != current_user.school_id:
        raise MenuAccessDeniedError("School access denied")
    if menu.status == WeeklyMenuStatus.REVOKED:
        raise MenuAccessDeniedError("Weekly menu is revoked")
    if menu.status != WeeklyMenuStatus.ARCHIVED:
        return menu

    restored_status = menu.archived_from_status
    if restored_status is None or restored_status == WeeklyMenuStatus.ARCHIVED:
        restored_status = WeeklyMenuStatus.PUBLISHED

    menu.status = restored_status
    menu.archived_from_status = None
    menu.updated_by = current_user.id
    menu.updated_at = datetime.now(UTC)
    await menu.save()
    return menu


async def _save_template_and_propagate(
    source: WeeklyMenu,
    actor: User,
    expected_revision: int,
    previous_source_days: list[DailyMenu],
) -> None:
    if source.id is None:
        raise RuntimeError("Persisted weekly menu is required")

    copies = await WeeklyMenu.find(
        WeeklyMenu.source_menu_id == source.id,
    ).to_list()
    previous_source = await WeeklyMenu.get(source.id)
    if previous_source is not None:
        dates_changed = (
            source.starts_on != previous_source.starts_on
            or source.ends_on != previous_source.ends_on
            or {day.weekday: day.date for day in source.days}
            != {day.weekday: day.date for day in previous_source.days}
        )
        if dates_changed and (
            source.cycle_template_id is not None
            or copies
            or previous_source.published_at is not None
        ):
            raise MenuValidationError(
                "Published weekly menu dates cannot be changed. "
                "Assign the cycle to a new week instead."
            )
        if dates_changed:
            _validate_calendar_dates(source)
    copies = [copy for copy in copies if copy.status != WeeklyMenuStatus.REVOKED]
    now = datetime.now(UTC)
    copy_revisions = [copy.revision for copy in copies]
    for copy in copies:
        _apply_template_update_to_copy(source, copy, previous_source_days, actor=actor, now=now)

    async def save_source_and_copies(session: Any) -> None:
        await _replace_weekly_menu_if_current(source, expected_revision, session=session)
        for copy, revision in zip(copies, copy_revisions, strict=True):
            await _replace_weekly_menu_if_current(copy, revision, session=session)

    async with get_mongo_client().start_session() as session:
        await session.with_transaction(save_source_and_copies)


async def _replace_weekly_menu_if_current(
    menu: WeeklyMenu,
    expected_revision: int,
    *,
    session: Any = None,
) -> None:
    if menu.id is None:
        raise RuntimeError("Persisted weekly menu is required")

    revision_filter: dict[str, Any]
    if expected_revision == 1:
        revision_filter = {"$or": [{"revision": 1}, {"revision": {"$exists": False}}]}
    else:
        revision_filter = {"revision": expected_revision}

    menu.revision = expected_revision + 1
    try:
        result = await WeeklyMenu.get_pymongo_collection().find_one_and_replace(
            {"_id": menu.id, "cycle_template_id": menu.cycle_template_id, **revision_filter},
            get_dict(menu),
            return_document=ReturnDocument.AFTER,
            session=session,
        )
    except DuplicateKeyError as exc:
        raise MenuVersionConflictError("На цей тиждень уже призначено меню") from exc
    if result is None:
        raise MenuVersionConflictError("Weekly menu was changed by another user")


def _apply_template_update_to_copy(
    source: WeeklyMenu,
    target: WeeklyMenu,
    previous_source_days: list[DailyMenu],
    *,
    actor: User,
    now: datetime,
) -> None:
    target.title = source.title
    target.meal_type = source.meal_type
    target.cycle_week = source.cycle_week
    target.starts_on = source.starts_on
    target.ends_on = source.ends_on
    target.days = _merge_distributed_days(source.days, target.days, previous_source_days)
    target.notes = source.notes
    target.source_file_name = source.source_file_name
    target.source_sheet_name = source.source_sheet_name
    target.updated_by = actor.id
    target.updated_at = now


def _merge_distributed_days(
    source_days: list[DailyMenu],
    current_days: list[DailyMenu],
    previous_source_days: list[DailyMenu],
) -> list[DailyMenu]:
    current_by_weekday = {day.weekday: day for day in current_days}
    previous_item_ids_by_weekday = {
        day.weekday: {item.id for item in day.items} for day in previous_source_days
    }
    merged_days: list[DailyMenu] = []

    for source_day in source_days:
        current_day = current_by_weekday.get(source_day.weekday)
        if current_day is not None and current_day.closed_at is not None:
            merged_days.append(deepcopy(current_day))
            continue

        merged_day = deepcopy(source_day)
        if current_day is not None:
            merged_day.not_served = current_day.not_served
            current_items_by_id = {
                item.id: item for item in current_day.items if item.id is not None
            }
            previous_item_ids = previous_item_ids_by_weekday.get(source_day.weekday, set())
            merged_day.items = [
                item
                for item in merged_day.items
                if item.id not in previous_item_ids or item.id in current_items_by_id
            ]
            matched_current_item_ids: set[PydanticObjectId] = set()

            for index, item in enumerate(merged_day.items):
                current_item = current_items_by_id.get(item.id)
                if current_item is not None:
                    matched_current_item_ids.add(current_item.id)
                    if current_item.is_school_customized:
                        overridden = deepcopy(current_item)
                        overridden.position = item.position
                        merged_day.items[index] = overridden
                    else:
                        item.servings = deepcopy(current_item.servings)

            # Preserve unmatched school items, including items removed from the template.
            unmatched_school_items = [
                item
                for item in current_day.items
                if item.id is not None and item.id not in matched_current_item_ids
            ]
            used_positions = {item.position for item in merged_day.items}
            for school_item in sorted(unmatched_school_items, key=lambda it: it.position):
                target_position = school_item.position
                while target_position in used_positions:
                    target_position += 1
                used_positions.add(target_position)

                preserved = deepcopy(school_item)
                preserved.position = target_position
                merged_day.items.append(preserved)

            merged_day.items.sort(key=lambda it: it.position)
            for position, item in enumerate(merged_day.items, start=1):
                item.position = position
            merged_day.reopened_at = current_day.reopened_at
            merged_day.reopened_by = current_day.reopened_by
        if merged_day.not_served:
            for item in merged_day.items:
                for serving in item.servings:
                    serving.children_count = 0
        merged_days.append(merged_day)

    source_weekdays = {day.weekday for day in source_days}
    merged_days.extend(
        deepcopy(day)
        for day in current_days
        if day.weekday not in source_weekdays and day.closed_at is not None
    )
    return sorted(merged_days, key=lambda day: list(Weekday).index(day.weekday))


def _school_dish_override(source: DailyMenuItem, school: DailyMenuItem) -> bool:
    return any(
        getattr(source, field) != getattr(school, field)
        for field in (
            "kind",
            "source_text",
            "recipe_card_number",
            "dish_card_id",
            "dish_card_version_id",
            "product_ingredient_id",
            "product_name_snapshot",
            "name",
            "allergen_codes",
            "portions",
            "notes",
        )
    )


async def _removed_school_item_ids(
    copies: list[WeeklyMenu],
) -> dict[PydanticObjectId, dict[Weekday, set[PydanticObjectId]]]:
    copy_ids = [copy.id for copy in copies if copy.id is not None]
    if not copy_ids:
        return {}

    requests = await MenuChangeRequest.find(
        {"menu_id": {"$in": copy_ids}, "changes.field": "item_removed"}
    ).to_list()
    removed: dict[PydanticObjectId, dict[Weekday, set[PydanticObjectId]]] = {}
    for request in requests:
        for change in request.changes:
            if change.field == "item_removed":
                removed.setdefault(request.menu_id, {}).setdefault(change.weekday, set()).add(
                    change.item_id
                )
    return removed


def _republish_previous_source_days(
    source_days: list[DailyMenu],
    current_days: list[DailyMenu],
    removed_item_ids: dict[Weekday, set[PydanticObjectId]],
) -> list[DailyMenu]:
    previous_days = deepcopy(current_days)
    previous_by_weekday = {day.weekday: day for day in previous_days}
    for source_day in source_days:
        previous_day = previous_by_weekday.get(source_day.weekday)
        if previous_day is None:
            continue
        existing_ids = {item.id for item in previous_day.items}
        for source_item in source_day.items:
            if (
                source_item.id in removed_item_ids.get(source_day.weekday, set())
                and source_item.id not in existing_ids
            ):
                deleted_item = deepcopy(source_item)
                deleted_item.position = len(previous_day.items) + 1
                previous_day.items.append(deleted_item)
    return previous_days


def _validate_calendar_dates(menu: WeeklyMenu) -> None:
    if menu.starts_on is None:
        return
    if menu.starts_on.weekday() != 0:
        raise MenuValidationError("Week must start on Monday")
    if menu.ends_on is not None and menu.ends_on < menu.starts_on:
        raise MenuValidationError("Weekly menu end date cannot be before start date")
    for day in menu.days:
        expected = menu.starts_on + timedelta(days=list(Weekday).index(day.weekday))
        if day.date is not None and day.date != expected:
            raise MenuValidationError("Daily menu date must match its calendar week")


def _build_scheduled_menu(source: WeeklyMenu, starts_on: Date) -> WeeklyMenu:
    days = [
        DailyMenu(
            weekday=day.weekday,
            date=starts_on + timedelta(days=list(Weekday).index(day.weekday)),
            notes=day.notes,
            items=[
                item.model_copy(
                    deep=True,
                    update={
                        "id": PydanticObjectId(),
                        "servings": [],
                        "is_school_added": False,
                        "is_school_customized": False,
                    },
                )
                for item in day.items
            ],
        )
        for day in source.days
    ]
    return WeeklyMenu(
        id=PydanticObjectId(),
        cycle_template_id=source.cycle_template_id or source.id,
        title=f"{source.title[:230]} · {starts_on:%d.%m.%Y}",
        meal_type=source.meal_type,
        cycle_week=source.cycle_week,
        starts_on=starts_on,
        ends_on=starts_on + timedelta(days=4),
        days=days,
        notes=source.notes,
        source_file_name=source.source_file_name,
        source_sheet_name=source.source_sheet_name,
        created_by=source.created_by,
    )


def _build_school_copy(source: WeeklyMenu, school: School, actor: User) -> WeeklyMenu:
    now = datetime.now(UTC)
    return WeeklyMenu(
        id=PydanticObjectId(),
        title=source.title,
        school_id=school.id,
        source_menu_id=source.id,
        meal_type=source.meal_type,
        cycle_week=source.cycle_week,
        starts_on=source.starts_on,
        ends_on=source.ends_on,
        status=WeeklyMenuStatus.PUBLISHED,
        days=[
            DailyMenu(
                weekday=day.weekday,
                date=day.date,
                notes=day.notes,
                items=[
                    item.model_copy(
                        deep=True,
                        update={
                            "servings": [],
                            "is_school_added": False,
                            "is_school_customized": False,
                        },
                    )
                    for item in day.items
                ],
            )
            for day in source.days
        ],
        notes=source.notes,
        source_file_name=source.source_file_name,
        source_sheet_name=source.source_sheet_name,
        published_at=now,
        created_by=actor.id,
        updated_by=actor.id,
        created_at=now,
        updated_at=now,
    )


async def _assign_cycle_to_week(
    template_id: PydanticObjectId,
    starts_on: Date,
    schools: list[School],
    actor: User,
    *,
    replace_existing: bool = False,
    expected_conflicts: list[AssignmentExpectation] | None = None,
) -> PublishWeeklyMenuResponse:
    school_ids = [school.id for school in schools if school.id is not None]

    async def assign(session: Any) -> PublishWeeklyMenuResponse:
        target_schools = await _get_publish_target_schools(school_ids, actor, session=session)
        template = await WeeklyMenu.get(template_id, session=session)
        if template is None:
            raise MenuNotFoundError("Weekly menu not found")
        await _authorize_menu_access(template, actor)
        if template.cycle_template_id is not None:
            template = await WeeklyMenu.get(template.cycle_template_id, session=session)
            if template is None:
                raise MenuNotFoundError("Weekly menu not found")
            await _authorize_menu_access(template, actor)
        if template.status in {WeeklyMenuStatus.ARCHIVED, WeeklyMenuStatus.REVOKED}:
            raise MenuValidationError("Archived weekly menus cannot be published")
        if template.starts_on is not None and (
            template.published_at is not None
            or template.status == WeeklyMenuStatus.PUBLISHED
            or await WeeklyMenu.find_one({"source_menu_id": template.id}, session=session)
        ):
            legacy = template
            template = _build_scheduled_menu(legacy, legacy.starts_on)
            template.cycle_template_id = None
            template.title = legacy.title
            template.starts_on = None
            template.ends_on = None
            template.updated_by = actor.id
            for day in template.days:
                day.date = None
            await template.insert(session=session)
            # Updating the same legacy document serializes concurrent promotions in the transaction.
            # Keep its historical payload, revision and timestamps intact.
            await WeeklyMenu.get_pymongo_collection().update_one(
                {"_id": legacy.id},
                {"$set": {"cycle_template_id": template.id}},
                session=session,
            )
            await WeeklyMenu.get_pymongo_collection().update_many(
                {"cycle_template_id": legacy.id},
                {"$set": {"cycle_template_id": template.id}},
                session=session,
            )
        source = await WeeklyMenu.find_one(
            {"cycle_template_id": template.id, "starts_on": starts_on}, session=session
        )
        is_new = source is None
        if source is None:
            source = _build_scheduled_menu(template, starts_on)
            source.status = WeeklyMenuStatus.PUBLISHED
            source.published_at = datetime.now(UTC)
            source.updated_by = actor.id
        else:
            await _authorize_menu_access(source, actor)
            if source.status in {WeeklyMenuStatus.ARCHIVED, WeeklyMenuStatus.REVOKED}:
                raise MenuValidationError("Призначений тиждень в архіві або відкликаний")
        _validate_calendar_dates(source)
        try:
            await resolve_menu_item_references(
                deepcopy([item for day in source.days for item in day.items])
            )
        except MenuReferenceError as exc:
            raise MenuValidationError(str(exc)) from exc

        occupied = await WeeklyMenu.find(
            {
                "school_id": {"$in": school_ids},
                "meal_type": source.meal_type.value,
                "starts_on": starts_on,
                "status": WeeklyMenuStatus.PUBLISHED.value,
            },
            session=session,
        ).to_list()
        conflicts = [copy for copy in occupied if copy.source_menu_id != source.id]
        details = [
            {
                "school_id": str(copy.school_id),
                "menu_id": str(copy.id),
                "revision": copy.revision,
                "existing_title": copy.title,
                "source_menu_id": str(copy.source_menu_id) if copy.source_menu_id else None,
                "requested_title": source.title,
            }
            for copy in conflicts
        ]
        if conflicts and not replace_existing:
            raise AssignmentConflictError(details)
        if replace_existing:
            expected = {
                (item.school_id, item.menu_id, item.revision) for item in expected_conflicts or []
            }
            actual = {(copy.school_id, copy.id, copy.revision) for copy in conflicts}
            # A disappeared conflict is safe; a new/edited assignment needs fresh confirmation.
            if not actual.issubset(expected):
                raise AssignmentConflictError(details)
        existing_school_ids = {
            copy.school_id for copy in occupied if copy.source_menu_id == source.id
        }
        copies = [
            _build_school_copy(source, school, actor)
            for school in target_schools
            if school.id not in existing_school_ids
        ]
        for copy in conflicts:
            await _authorize_menu_access(copy, actor)
            await _revoke_copy(copy, actor, "replaced", session)
        if is_new:
            await source.insert(session=session)
        if copies:
            await WeeklyMenu.insert_many(copies, session=session)
        active = await WeeklyMenu.find(
            {
                "school_id": {"$in": school_ids},
                "meal_type": source.meal_type.value,
                "starts_on": starts_on,
                "status": WeeklyMenuStatus.PUBLISHED.value,
            },
            session=session,
        ).to_list()
        if len(active) != len(school_ids) or any(
            copy.source_menu_id != source.id for copy in active
        ):
            raise MenuVersionConflictError("Assignment postconditions failed")
        return PublishWeeklyMenuResponse(
            source_menu_id=source.id,
            target_school_ids=school_ids,
            created_menu_ids=[copy.id for copy in copies],
            replaced_menu_ids=[copy.id for copy in conflicts],
            skipped_existing_school_ids=[sid for sid in school_ids if sid in existing_school_ids],
        )

    for attempt in range(2):
        try:
            async with get_mongo_client().start_session() as session:
                return await session.with_transaction(assign)
        except DuplicateKeyError as exc:
            # Re-read after an identical concurrent assignment wins its unique-key race.
            if attempt:
                raise MenuVersionConflictError(
                    "На цей тиждень уже призначено меню. Повторіть запит."
                ) from exc
    raise RuntimeError("Unreachable assignment retry")


async def publish_weekly_menu(
    menu_id: PydanticObjectId,
    data: PublishWeeklyMenuRequest,
    admin: User,
) -> PublishWeeklyMenuResponse:
    source = await get_weekly_menu(menu_id, admin)

    if source.school_id is not None:
        raise MenuValidationError("Only template weekly menus can be published")
    if data.starts_on is not None and source.cycle_template_id is not None:
        source = await get_weekly_menu(source.cycle_template_id, admin)
    if source.status == WeeklyMenuStatus.ARCHIVED:
        raise MenuValidationError("Archived weekly menus cannot be published")

    target_schools = await _get_publish_target_schools(data.school_ids, admin)
    if data.starts_on is not None:
        return await _assign_cycle_to_week(
            source.id,
            data.starts_on,
            target_schools,
            admin,
            replace_existing=data.replace_existing,
            expected_conflicts=data.expected_conflicts,
        )
    _validate_calendar_dates(source)
    source_revision = source.revision
    try:
        # Validate a copy: publishing must preserve stored version IDs and nutrition snapshots.
        await resolve_menu_item_references(
            deepcopy([item for day in source.days for item in day.items])
        )
    except MenuReferenceError as exc:
        raise MenuValidationError(str(exc)) from exc
    target_school_ids = [school.id for school in target_schools if school.id is not None]
    existing_copies = await WeeklyMenu.find(
        WeeklyMenu.source_menu_id == source.id,
        {"school_id": {"$in": target_school_ids}},
    ).to_list()
    existing_copies_by_school_id = {
        copy.school_id: copy for copy in existing_copies if copy.school_id is not None
    }
    replaced_copies: list[WeeklyMenu] = []
    skipped_existing_school_ids: list[PydanticObjectId] = []
    for school_id in target_school_ids:
        existing_copy = existing_copies_by_school_id.get(school_id)
        if existing_copy is None:
            continue
        if data.replace_existing and existing_copy.status != WeeklyMenuStatus.REVOKED:
            replaced_copies.append(existing_copy)
        else:
            skipped_existing_school_ids.append(school_id)

    now = datetime.now(UTC)
    replaced_copy_revisions = [copy.revision for copy in replaced_copies]
    removed_item_ids = await _removed_school_item_ids(replaced_copies)
    for copy in replaced_copies:
        previous_source_days = _republish_previous_source_days(
            source.days,
            copy.days,
            removed_item_ids.get(copy.id, {}),
        )
        _apply_template_update_to_copy(
            source,
            copy,
            previous_source_days,
            actor=admin,
            now=now,
        )

    source.status = WeeklyMenuStatus.PUBLISHED
    source.published_at = now
    source.updated_by = admin.id
    source.updated_at = now
    new_copies = [
        _build_school_copy(source, school, admin)
        for school in target_schools
        if school.id not in existing_copies_by_school_id
    ]

    async def save_publication(session: Any) -> None:
        await _replace_weekly_menu_if_current(source, source_revision, session=session)
        if new_copies:
            await WeeklyMenu.insert_many(new_copies, session=session)
        for copy, revision in zip(replaced_copies, replaced_copy_revisions, strict=True):
            await _replace_weekly_menu_if_current(copy, revision, session=session)

    try:
        async with get_mongo_client().start_session() as session:
            await session.with_transaction(save_publication)
    except DuplicateKeyError as exc:
        raise MenuVersionConflictError(
            "Меню вже призначається на цей тиждень. Повторіть запит"
        ) from exc

    return PublishWeeklyMenuResponse(
        source_menu_id=source.id,
        target_school_ids=target_school_ids,
        created_menu_ids=[copy.id for copy in new_copies if copy.id is not None],
        replaced_menu_ids=[copy.id for copy in replaced_copies if copy.id is not None],
        skipped_existing_school_ids=skipped_existing_school_ids,
    )


async def preview_weekly_menu_import(
    file: UploadFile,
    *,
    meal_type: MealType,
    sheet_name: str | None,
    title: str | None,
    current_user: User,
) -> WeeklyMenuImportPreviewResponse:
    content = await file.read()
    preview = await _preview_weekly_menu_workbook_with_references(
        content,
        filename=file.filename or "",
        meal_type=meal_type,
        sheet_name=sheet_name,
        title=title,
    )
    expires_at = datetime.now(UTC) + timedelta(
        minutes=get_settings().menu_import_preview_ttl_minutes
    )
    preview_session = MenuImportPreviewSession(
        owner_user_id=current_user.id,
        filename=file.filename or "",
        meal_type=meal_type,
        available_sheet_names=preview.available_sheet_names,
        selected_sheet_name=preview.selected_sheet_name,
        parsed_sheet_names=preview.parsed_sheet_names,
        title_override=title,
        diagnostics=preview.diagnostics,
        menu_payload=preview.menu.model_dump(mode="json") if preview.menu is not None else None,
        menu_payloads=[preview_item.menu.model_dump(mode="json") for preview_item in preview.menus],
        expires_at=expires_at,
    )
    await preview_session.insert()

    return _build_import_preview_response(
        preview_id=preview_session.id,
        filename=file.filename or "",
        preview=preview,
        expires_at=expires_at,
    )


async def create_weekly_menu_from_import(
    file: UploadFile,
    *,
    meal_type: MealType,
    sheet_name: str | None,
    title: str | None,
    school_id: PydanticObjectId | None,
    current_user: User,
) -> WeeklyMenu:
    content = await file.read()
    preview = await _preview_weekly_menu_workbook_with_references(
        content,
        filename=file.filename or "",
        meal_type=meal_type,
        sheet_name=sheet_name,
        title=title,
    )

    errors = [
        diagnostic
        for diagnostic in preview.diagnostics
        if diagnostic.level == MenuImportDiagnosticLevel.ERROR
    ]
    if errors:
        raise MenuImportError(_format_diagnostic_messages(errors))
    if not preview.menus:
        raise MenuImportError("Workbook does not contain importable menu sheets")
    if sheet_name is None and len(preview.menus) > 1:
        raise MenuImportError(
            "Workbook contains multiple menu sheets; use import preview + commit "
            "to import them together"
        )

    menu_request = deepcopy(preview.menus[0].menu)
    menu_request.school_id = school_id
    return await create_weekly_menu(
        menu_request,
        current_user=current_user,
        portion_policy=PortionResolutionPolicy.LEGACY,
    )


async def commit_weekly_menu_import(
    preview_id: PydanticObjectId,
    *,
    school_id: PydanticObjectId | None,
    current_user: User,
) -> WeeklyMenuImportCommitResponse:
    preview_session = await MenuImportPreviewSession.get(preview_id)
    if preview_session is None:
        raise MenuImportError("Import preview not found")
    if preview_session.owner_user_id != current_user.id:
        raise MenuAccessDeniedError("Import preview belongs to another administrator")
    if preview_session.expires_at <= datetime.now(UTC):
        raise MenuImportError("Import preview has expired; upload the workbook again")
    if (
        preview_session.status.value == "committed"
        or preview_session.committed_menu_id is not None
        or preview_session.committed_menu_ids
    ):
        raise MenuImportError("Import preview was already committed")
    if preview_session.status.value == "committing":
        raise MenuImportError("Import preview is already being committed")
    if preview_session.status.value == "failed":
        raise MenuImportError("Import preview commit previously failed; upload the workbook again")
    if any(
        diagnostic.level == MenuImportDiagnosticLevel.ERROR
        for diagnostic in preview_session.diagnostics
    ):
        raise MenuImportError("Import preview contains errors and cannot be committed")

    payloads = preview_session.menu_payloads
    if not payloads and preview_session.menu_payload is not None:
        payloads = [preview_session.menu_payload]
    if not payloads:
        raise MenuImportError("Import preview does not contain menu payloads")

    claimed_document = await MenuImportPreviewSession.get_pymongo_collection().find_one_and_update(
        {
            "_id": preview_session.id,
            "owner_user_id": current_user.id,
            "expires_at": {"$gt": datetime.now(UTC)},
            "$and": [
                {
                    "$or": [
                        {"status": "previewed"},
                        {"status": {"$exists": False}},
                    ]
                },
                {
                    "$or": [
                        {"committed_menu_ids": []},
                        {"committed_menu_ids": {"$exists": False}},
                    ]
                },
                {
                    "$or": [
                        {"committed_menu_id": None},
                        {"committed_menu_id": {"$exists": False}},
                    ]
                },
            ],
        },
        {
            "$set": {
                "status": "committing",
                "commit_error": None,
                "updated_at": datetime.now(UTC),
            }
        },
        return_document=ReturnDocument.AFTER,
    )
    if claimed_document is None:
        raise MenuImportError("Import preview is already being committed or was committed")

    created_menu_ids: list[PydanticObjectId] = []
    menus: list[WeeklyMenu] = []
    try:
        for payload in payloads:
            menu_request = CreateWeeklyMenuRequest.model_validate(payload)
            menu_request.school_id = school_id
            menu = await create_weekly_menu(
                menu_request,
                current_user=current_user,
                portion_policy=PortionResolutionPolicy.LEGACY,
            )
            menus.append(menu)
            created_menu_ids.append(menu.id)
    except Exception as exc:
        if created_menu_ids:
            await WeeklyMenu.get_pymongo_collection().delete_many(
                {"_id": {"$in": created_menu_ids}}
            )
        await MenuImportPreviewSession.get_pymongo_collection().update_one(
            {"_id": preview_session.id, "status": "committing"},
            {
                "$set": {
                    "status": "failed",
                    "commit_error": str(exc)[:500],
                    "updated_at": datetime.now(UTC),
                }
            },
        )
        raise

    await MenuImportPreviewSession.get_pymongo_collection().update_one(
        {"_id": preview_session.id, "status": "committing"},
        {
            "$set": {
                "status": "committed",
                "committed_menu_id": menus[0].id if menus else None,
                "committed_menu_ids": created_menu_ids,
                "updated_at": datetime.now(UTC),
            }
        },
    )

    return WeeklyMenuImportCommitResponse(
        preview_id=preview_session.id,
        school_id=school_id,
        created_menu_ids=created_menu_ids,
        menu=WeeklyMenuResponse.from_menu(menus[0]) if menus else None,
        menus=[WeeklyMenuResponse.from_menu(menu) for menu in menus],
    )


async def export_weekly_menu_workbook(
    menu_id: PydanticObjectId,
    current_user: User,
) -> tuple[str, bytes]:
    menu = await get_weekly_menu(menu_id, current_user)
    try:
        content = await asyncio.to_thread(build_export_workbook, [menu])
    except XlsxMenuError as exc:
        raise MenuImportError(str(exc)) from exc
    return _export_filename(menu), content


async def export_many_weekly_menu_workbooks(
    menu_ids: list[PydanticObjectId],
    current_user: User,
) -> tuple[str, bytes]:
    if len(menu_ids) > 4:
        raise MenuImportError("Can export at most four weekly menus in one workbook")
    menus = [await get_weekly_menu(menu_id, current_user) for menu_id in menu_ids]
    try:
        content = await asyncio.to_thread(build_export_workbook, menus)
    except XlsxMenuError as exc:
        raise MenuImportError(str(exc)) from exc
    return "weekly-menus.xlsx", content


async def generate_weekly_menu_template_workbook() -> tuple[str, bytes]:
    try:
        content = await asyncio.to_thread(build_template_workbook, weeks=4)
    except XlsxMenuError as exc:
        raise MenuImportError(str(exc)) from exc
    return "weekly-menu-template.xlsx", content


def parse_weekly_menu_workbook(
    content: bytes,
    *,
    filename: str,
    meal_type: MealType,
    sheet_name: str | None = None,
    title: str | None = None,
) -> tuple[CreateWeeklyMenuRequest, str]:
    preview = preview_weekly_menu_workbook(
        content,
        filename=filename,
        meal_type=meal_type,
        sheet_name=sheet_name,
        title=title,
    )
    errors = [
        diagnostic
        for diagnostic in preview.diagnostics
        if diagnostic.level == MenuImportDiagnosticLevel.ERROR
    ]
    if errors:
        raise MenuImportError(_format_diagnostic_messages(errors))
    if preview.menu is None:
        raise MenuImportError("Workbook does not contain importable menu sheets")
    return preview.menu, preview.menu.source_sheet_name or preview.selected_sheet_name or ""


def preview_weekly_menu_workbook(
    content: bytes,
    *,
    filename: str,
    meal_type: MealType,
    sheet_name: str | None = None,
    title: str | None = None,
) -> ParsedWeeklyMenuPreview:
    try:
        return preview_xlsx_weekly_menu_workbook(
            content,
            filename=filename,
            meal_type=meal_type,
            sheet_name=sheet_name,
            title=title,
        )
    except XlsxMenuError as exc:
        raise MenuImportError(str(exc)) from exc


async def _preview_weekly_menu_workbook_with_references(
    content: bytes,
    *,
    filename: str,
    meal_type: MealType,
    sheet_name: str | None = None,
    title: str | None = None,
) -> ParsedWeeklyMenuPreview:
    preview = await asyncio.to_thread(
        preview_weekly_menu_workbook,
        content,
        filename=filename,
        meal_type=meal_type,
        sheet_name=sheet_name,
        title=title,
    )
    await hydrate_preview_references(preview)
    return preview


async def _to_daily_menus(
    data: list[DailyMenuPayload],
    *,
    policy: PortionResolutionPolicy = PortionResolutionPolicy.EXPLICIT_OUTPUT,
    previous_days: list[DailyMenu] | None = None,
) -> list[DailyMenu]:
    days = [
        DailyMenu(
            not_served=day.not_served,
            weekday=day.weekday,
            date=day.date,
            items=sorted(
                [_to_daily_menu_item(item) for item in day.items],
                key=lambda item: item.position,
            ),
            notes=day.notes,
        )
        for day in data
    ]
    try:
        await resolve_menu_item_references(
            [item for day in days for item in day.items],
            policy=policy,
            previous_items={
                item.id: item for day in previous_days or [] for item in day.items
            },
        )
    except MenuReferenceError as exc:
        raise MenuValidationError(str(exc)) from exc

    return sorted(days, key=lambda day: list(Weekday).index(day.weekday))


def _to_daily_menu_item(data: DailyMenuItemPayload) -> DailyMenuItem:
    return DailyMenuItem(
        id=data.id or PydanticObjectId(),
        position=data.position,
        kind=data.kind,
        source_text=data.source_text,
        recipe_card_number=data.recipe_card_number,
        dish_card_id=data.dish_card_id,
        dish_card_version_id=data.dish_card_version_id,
        product_ingredient_id=data.product_ingredient_id,
        product_name_snapshot=data.product_name_snapshot,
        name=data.name,
        allergen_codes=data.allergen_codes,
        portions=[_to_menu_portion(portion) for portion in data.portions],
        servings=[_to_serving_count(serving) for serving in data.servings],
        notes=data.notes,
        is_school_added=data.is_school_added,
        is_school_customized=data.is_school_customized,
    )


def _to_menu_portion(data: MenuPortionPayload) -> MenuPortion:
    return MenuPortion(
        age_group=data.age_group,
        yield_amount=data.yield_amount,
        dish_card_portion_variant_id=data.dish_card_portion_variant_id,
        calculated_from=data.calculated_from,
        nutrition=MenuNutrition(**data.nutrition.model_dump()),
        normative_contributions=data.normative_contributions,
    )


def _to_serving_count(data: MenuItemServingCountPayload) -> MenuItemServingCount:
    return MenuItemServingCount(
        school_group_id=data.school_group_id,
        age_group=data.age_group,
        children_count=data.children_count,
    )


async def _authorize_menu_access(menu: WeeklyMenu, current_user: User) -> None:
    if current_user.role == UserRole.OWNER:
        return

    if current_user.role == UserRole.TECHNOLOGIST:
        await _ensure_menu_permission(current_user)
        return

    if current_user.role == UserRole.ADMIN:
        await _ensure_menu_permission(current_user)

        if menu.school_id is None:
            if menu.created_by == current_user.id:
                return
            raise MenuAccessDeniedError("Menu access denied")

        await _ensure_admin_school_access(current_user, menu.school_id)
        return

    if menu.school_id != current_user.school_id:
        raise MenuAccessDeniedError("School access denied")
    if menu.status == WeeklyMenuStatus.REVOKED:
        raise MenuAccessDeniedError("Weekly menu is revoked")
    if menu.status == WeeklyMenuStatus.ARCHIVED:
        raise MenuAccessDeniedError("Menu access denied")


async def _get_active_school(school_id: PydanticObjectId) -> School:
    school = await School.get(school_id)
    if school is None:
        raise MenuValidationError("School not found")
    if not school.is_active:
        raise MenuValidationError("School is inactive")
    return school


async def _get_active_school_for_user(
    school_id: PydanticObjectId,
    current_user: User,
) -> School:
    school = await _get_active_school(school_id)

    if current_user.role == UserRole.ADMIN and school.admin_owner_id != current_user.id:
        raise MenuAccessDeniedError("School access denied")

    return school


async def _get_publish_target_schools(
    school_ids: list[PydanticObjectId] | None,
    current_user: User,
    *,
    session: Any = None,
) -> list[School]:
    if school_ids is None:
        if current_user.role == UserRole.ADMIN:
            return (
                await School.find(
                    School.is_active == True,  # noqa: E712
                    School.admin_owner_id == current_user.id,
                )
                .sort("name")
                .to_list()
            )

        return await School.find(School.is_active == True).sort("name").to_list()  # noqa: E712

    unique_school_ids = list(dict.fromkeys(school_ids))
    schools = await School.find({"_id": {"$in": unique_school_ids}}, session=session).to_list()
    schools_by_id = {school.id: school for school in schools}

    ordered_schools: list[School] = []
    for school_id in unique_school_ids:
        school = schools_by_id.get(school_id)
        if school is None:
            raise MenuValidationError("School not found")
        if not school.is_active:
            raise MenuValidationError("School is inactive")
        if current_user.role == UserRole.ADMIN and school.admin_owner_id != current_user.id:
            raise MenuAccessDeniedError("School access denied")
        ordered_schools.append(school)
    return ordered_schools


async def _ensure_menu_permission(current_user: User) -> None:
    if not await user_has_permissions(current_user, AdminPermission.MENUS_MANAGE):
        raise MenuAccessDeniedError("Insufficient permissions")


async def _ensure_admin_school_access(
    current_user: User,
    school_id: PydanticObjectId,
) -> None:
    school = await School.get(school_id)

    if school is None:
        raise MenuValidationError("School not found")
    if current_user.role == UserRole.ADMIN and school.admin_owner_id != current_user.id:
        raise MenuAccessDeniedError("School access denied")


async def _get_admin_school_ids(current_user: User) -> list[PydanticObjectId]:
    schools = await School.find(School.admin_owner_id == current_user.id).to_list()
    return [school.id for school in schools if school.id is not None]


def _ensure_change_request_access(current_user: User) -> None:
    if current_user.role not in {UserRole.OWNER, UserRole.ADMIN, UserRole.TECHNOLOGIST}:
        raise MenuAccessDeniedError("Only owner or technologist can review menu changes")


def _build_menu_change_request(
    menu: WeeklyMenu,
    current_user: User,
    changes: list[MenuFieldChange],
) -> MenuChangeRequest:
    if menu.id is None or menu.school_id is None or current_user.id is None:
        raise RuntimeError("Persisted menu and school user are required")

    return MenuChangeRequest(
        menu_id=menu.id,
        source_menu_id=menu.source_menu_id,
        school_id=menu.school_id,
        submitted_by=current_user.id,
        menu_title=menu.title,
        meal_type=menu.meal_type,
        cycle_week=menu.cycle_week,
        starts_on=menu.starts_on,
        ends_on=menu.ends_on,
        days_snapshot=deepcopy(menu.days),
        changes=changes,
    )


def _collect_school_dish_changes(
    previous_days: list[DailyMenu],
    updated_days: list[DailyMenu],
) -> list[MenuFieldChange]:
    previous_items = {(day.weekday, item.id): item for day in previous_days for item in day.items}
    changes: list[MenuFieldChange] = []
    compared_fields = (
        "kind",
        "source_text",
        "recipe_card_number",
        "dish_card_id",
        "dish_card_version_id",
        "product_ingredient_id",
        "product_name_snapshot",
        "name",
        "allergen_codes",
        "portions",
        "notes",
    )

    for day in updated_days:
        for item in day.items:
            previous_item = previous_items.get((day.weekday, item.id))
            if previous_item is None:
                changes.append(
                    MenuFieldChange(
                        weekday=day.weekday,
                        item_id=item.id,
                        position=item.position,
                        field="item_added",
                        after_value=item.name,
                    )
                )
                continue

            previous_data = previous_item.model_dump(mode="json")
            updated_data = item.model_dump(mode="json")
            for field in compared_fields:
                before_value = previous_data.get(field)
                after_value = updated_data.get(field)
                if before_value == after_value:
                    continue
                changes.append(
                    MenuFieldChange(
                        weekday=day.weekday,
                        item_id=item.id,
                        position=item.position,
                        field=field,
                        before_value=before_value,
                        after_value=after_value,
                    )
                )

    updated_items = {
        (day.weekday, item.id): item
        for day in updated_days
        for item in day.items
        if item.id is not None
    }
    for day in previous_days:
        for prev_item in day.items:
            if (day.weekday, prev_item.id) not in updated_items:
                changes.append(
                    MenuFieldChange(
                        weekday=day.weekday,
                        item_id=prev_item.id,
                        position=prev_item.position,
                        field="item_removed",
                        before_value=prev_item.name,
                        after_value=None,
                    )
                )

    return changes


def _ensure_school_menu_shape_is_stable(
    current_menu: WeeklyMenu,
    new_days: list[DailyMenuPayload],
) -> None:
    current_days = {day.weekday: day for day in current_menu.days}
    submitted_days = {day.weekday: day for day in new_days}

    if len(submitted_days) != len(new_days):
        raise MenuValidationError("Weekly menu days must be unique")
    if current_days.keys() != submitted_days.keys():
        raise MenuValidationError("School users cannot add or remove menu days")

    for weekday, current_day in current_days.items():
        submitted_day = submitted_days[weekday]
        if submitted_day.date != current_day.date or submitted_day.notes != current_day.notes:
            raise MenuValidationError("School users cannot change day metadata")

        current_items_by_id = {item.id: item for item in current_day.items}
        submitted_positions = [item.position for item in submitted_day.items]
        if len(submitted_positions) != len(set(submitted_positions)):
            raise MenuValidationError("Daily menu item positions must be unique")

        submitted_items_with_id = sorted(
            (item for item in submitted_day.items if item.id is not None),
            key=lambda item: item.position,
        )
        submitted_ids = [item.id for item in submitted_items_with_id]

        if len(submitted_ids) != len(set(submitted_ids)):
            raise MenuValidationError(
                "School users cannot replace or reorder existing dish IDs",
            )

        if any(item_id not in current_items_by_id for item_id in submitted_ids):
            raise MenuValidationError(
                "School users cannot replace or reorder existing dish IDs",
            )

        removed_ids = set(current_items_by_id.keys()) - set(submitted_ids)

        if current_day.closed_at is not None and (
            removed_ids or len(submitted_day.items) != len(current_day.items)
        ):
            raise MenuValidationError("Closed daily menus cannot be changed")

        expected_surviving_order = [
            item.id for item in current_day.items if item.id in set(submitted_ids)
        ]
        if submitted_ids != expected_surviving_order:
            raise MenuValidationError(
                "School users cannot replace or reorder existing dish IDs",
            )

        # Deterministic position resequencing after successful validation
        submitted_day.items.sort(key=lambda it: it.position)
        for new_pos, it in enumerate(submitted_day.items, start=1):
            it.position = new_pos


def _ensure_closed_days_are_unchanged(
    current_days: list[DailyMenu],
    submitted_days: list[DailyMenuPayload],
) -> None:
    submitted_by_weekday = {day.weekday: day for day in submitted_days}
    for current_day in current_days:
        if current_day.closed_at is None:
            continue

        submitted_day = submitted_by_weekday.get(current_day.weekday)
        if submitted_day is None:
            raise MenuValidationError("Closed daily menus cannot be changed")
        if _day_content_dump(current_day) != _day_content_dump(submitted_day):
            raise MenuValidationError("Closed daily menus cannot be changed")


def _copy_day_close_metadata(
    current_days: list[DailyMenu],
    submitted_days: list[DailyMenu],
) -> None:
    current_by_weekday = {day.weekday: day for day in current_days}
    for submitted_day in submitted_days:
        current_day = current_by_weekday.get(submitted_day.weekday)
        if current_day is None:
            continue
        submitted_day.requirements_generated_hash = current_day.requirements_generated_hash
        submitted_day.closed_at = current_day.closed_at
        submitted_day.closed_by = current_day.closed_by
        submitted_day.close_reason = current_day.close_reason
        submitted_day.close_notification_pending = current_day.close_notification_pending
        submitted_day.close_notification_sent_at = current_day.close_notification_sent_at
        submitted_day.reopened_at = current_day.reopened_at
        submitted_day.reopened_by = current_day.reopened_by


def _day_content_dump(day: DailyMenu | DailyMenuPayload) -> dict[str, Any]:
    data = day.model_dump(mode="json")
    data.pop("requirements_generated_hash", None)
    data.pop("closed_at", None)
    data.pop("closed_by", None)
    data.pop("close_reason", None)
    data.pop("close_notification_pending", None)
    data.pop("close_notification_sent_at", None)
    data.pop("reopened_at", None)
    data.pop("reopened_by", None)
    return data


async def _ensure_school_servings_belong_to_school(
    school_id: PydanticObjectId | None,
    days: list[DailyMenuPayload],
    *,
    school: School | None = None,
) -> None:
    if school_id is None:
        raise MenuValidationError("School menu must belong to a school")

    if school is None:
        school = await School.get(school_id)
    if school is None:
        raise MenuValidationError("School not found")
    groups_by_id = {group.id: group for group in school.groups}

    for day in days:
        for item in day.items:
            for serving in item.servings:
                group = groups_by_id.get(serving.school_group_id)
                if group is None:
                    raise MenuValidationError("School group not found")
                if serving.age_group != group.age_group:
                    raise MenuValidationError("School group age group does not match")


def _build_import_preview_response(
    *,
    preview_id: PydanticObjectId,
    filename: str,
    preview: ParsedWeeklyMenuPreview,
    expires_at: datetime,
) -> WeeklyMenuImportPreviewResponse:
    return WeeklyMenuImportPreviewResponse(
        preview_id=preview_id,
        filename=filename,
        available_sheet_names=preview.available_sheet_names,
        selected_sheet_name=preview.selected_sheet_name,
        parsed_sheet_names=preview.parsed_sheet_names,
        diagnostics=[
            WeeklyMenuImportDiagnosticResponse.from_diagnostic(diagnostic)
            for diagnostic in preview.diagnostics
        ],
        commit_ready=preview.commit_ready,
        expires_at=expires_at,
        menu=preview.menu,
        menus=[
            WeeklyMenuImportPreviewItemResponse(
                sheet_name=preview_item.sheet_name,
                menu=preview_item.menu,
            )
            for preview_item in preview.menus
        ],
    )


def _format_diagnostic_messages(diagnostics: list[MenuImportDiagnostic]) -> str:
    formatted: list[str] = []
    for diagnostic in diagnostics:
        location = ""
        if diagnostic.sheet_name and diagnostic.cell:
            location = f" ({diagnostic.sheet_name}!{diagnostic.cell})"
        elif diagnostic.row_number is not None:
            location = f" (row {diagnostic.row_number})"
        formatted.append(f"{diagnostic.message}{location}")
    return "; ".join(formatted)


def _export_filename(menu: WeeklyMenu) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", menu.title.strip()).strip("-")
    if not slug:
        slug = f"weekly-menu-{menu.id}"
    return f"{slug}.xlsx"
