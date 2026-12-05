"""HiRes goal/aim commands. Evidence claims and human acceptance are separate.

No LLM, file scan or execution here. A goal owns an optimistic scope version;
aims are separate records, not another copy embedded in each goal document.
"""

import uuid
from copy import deepcopy

from sqlalchemy import insert, select

from . import schema as db
from .artifact_evidence import matches_reviewed_artifact
from .query import public_data
from .store import MapCoreConflict, canonical, fingerprint, identity, now

PROTECTED = {"awaiting_user_acceptance", "completed"}


class GoalCommands:
    def __init__(self, store, project_id):
        self.store, self.project_id = store, project_id

    def _live(self, conn):
        project = self.store._project(conn, self.project_id)
        if project["authority"] != "mapcore":
            raise MapCoreConflict(
                "Goal commands require live MapCore authority, not a staged import"
            )

    @staticmethod
    def _scope(specialist_id):
        if specialist_id:
            identity(specialist_id, "specialist_instance_id", 160)
        return ("specialist_goal", specialist_id) if specialist_id else ("project_goal", "overall")

    def _goal(self, conn, specialist_id):
        return self.store._entity(conn, self.project_id, *self._scope(specialist_id))

    def _aims(self, conn, specialist_id):
        return list(
            conn.execute(
                select(db.entities)
                .where(
                    db.entities.c.project_id == self.project_id,
                    db.entities.c.entity_type == "aim",
                    db.entities.c.owner_id == specialist_id,
                    db.entities.c.deleted.is_(False),
                )
                .order_by(db.entities.c.display_id, db.entities.c.entity_id)
            ).mappings()
        )

    def _version(self, conn, specialist_id, expected):
        row = self._goal(conn, specialist_id)
        actual = int((row or {}).get("payload", {}).get("map_version") or 0)
        if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
            raise ValueError("expected_map_version must be a non-negative integer")
        if expected != actual:
            raise MapCoreConflict(
                f"Goal map changed: expected version {expected}, current version {actual}"
            )
        return row

    def _view(self, conn, specialist_id):
        row = self._goal(conn, specialist_id)
        payload = (row or {}).get("payload", {})
        aims = self._aims(conn, specialist_id)
        return public_data(
            {
                "schema": "mapcore.goals.v1",
                "authority": "mapcore",
                "specialist_instance_id": specialist_id or None,
                "map_version": int(payload.get("map_version") or 0),
                "direction": str(payload.get("direction") or ""),
                "milestones": [
                    {
                        **deepcopy(r["payload"]),
                        "map_entity_id": r["entity_id"],
                        "map_revision": r["revision"],
                    }
                    for r in aims
                ],
                "counts": {
                    "total": len(aims),
                    "completed": sum(r["status"] == "completed" for r in aims),
                    "awaiting_acceptance": sum(
                        r["status"] == "awaiting_user_acceptance" for r in aims
                    ),
                },
            }
        )

    def view(self, specialist_id=""):
        self._scope(specialist_id)
        with self.store.read_snapshot() as conn:
            self._live(conn)
            return self._view(conn, specialist_id)

    def _command(self, kind, *, actor, request_id, args, apply):
        identity(request_id, "request_id", 240)
        if actor.kind not in {"human", "specialist"}:
            raise ValueError("A bound Specialist or human must issue a goal command")
        key = "goals." + kind + ":" + fingerprint([actor.kind, actor.actor_id, request_id])
        digest = fingerprint([kind, actor.__dict__, args])
        with self.store.transaction(self.project_id) as tx:
            self._live(tx.conn)
            prior = (
                tx.conn.execute(
                    select(db.command_receipts).where(
                        db.command_receipts.c.project_id == self.project_id,
                        db.command_receipts.c.command_key == key,
                    )
                )
                .mappings()
                .first()
            )
            if prior:
                if prior["request_hash"] != digest:
                    raise MapCoreConflict("Goal request ID was already used with different content")
                return deepcopy(prior["result"])
            operation = "gcmd_" + fingerprint([self.project_id, key])[:40]
            result = apply(tx, operation)
            tx.conn.execute(
                insert(db.command_receipts).values(
                    project_id=self.project_id,
                    command_key=key,
                    request_hash=digest,
                    result=result,
                    created_at=now(),
                )
            )
            return deepcopy(result)

    @staticmethod
    def _authorize(actor, specialist_id):
        if actor.kind == "specialist" and (not specialist_id or actor.actor_id != specialist_id):
            raise ValueError("A Specialist may modify only its own goal/aims")

    def _touch(self, tx, row, specialist_id, direction, *, actor, operation):
        previous = (row or {}).get("payload", {})
        version = int(previous.get("map_version") or 0) + 1
        # Legacy embedded milestones remain in immutable imported revisions only.
        payload = {
            "direction": direction,
            "map_version": version,
            "specialist_instance_id": specialist_id or None,
            "updated_at": now(),
        }
        changed_direction = direction != previous.get("direction")
        event = (
            ("specialist.goals_changed" if specialist_id else "project.goal_changed")
            if changed_direction
            else "goal.scope_advanced"
        )
        tx.put(
            *self._scope(specialist_id),
            payload,
            expected_revision=(row or {}).get("revision", 0),
            actor=actor,
            event_type=event,
            owner_id=specialist_id,
            idempotency_key=operation + ":scope",
            operation_id=operation,
        )
        return version

    def _write_aim(
        self,
        tx,
        row,
        payload,
        *,
        specialist_id,
        actor,
        operation,
        event="aim.updated",
        deleted=False,
    ):
        entity_id = (
            row["entity_id"]
            if row
            else (specialist_id or "project") + ":" + payload["milestone_id"]
        )
        return tx.put(
            "aim",
            entity_id,
            payload,
            expected_revision=(row or {}).get("revision", 0),
            actor=actor,
            event_type=event,
            owner_id=specialist_id,
            display_id=f"{int(payload.get('position') or 0):05d}",
            deleted=deleted,
            idempotency_key=operation + ":aim:" + fingerprint(entity_id)[:24],
            operation_id=operation,
        )

    def _referenced(self, conn, aim, specialist_id):
        ids = {aim["entity_id"], aim["payload"].get("milestone_id"), aim["payload"].get("id")}
        tasks = conn.execute(
            select(db.entities).where(
                db.entities.c.project_id == self.project_id,
                db.entities.c.entity_type == "task",
                db.entities.c.owner_id == specialist_id if specialist_id else True,
                db.entities.c.deleted.is_(False),
            )
        ).mappings()
        for task in tasks:
            payload = task["payload"]
            ref = payload.get("plan_ref")
            if ref:
                plan = self.store._entity(
                    conn, self.project_id, "task_plan", ref["entity_id"], revision=ref["revision"]
                )
                payload = (plan or {}).get("payload", {}).get("plan", {})
            if ids.intersection(payload.get("target_milestone_ids") or []):
                return True
        return False

    def update(
        self, *, specialist_id="", direction, milestones, actor, expected_version, request_id
    ):
        self._scope(specialist_id)
        self._authorize(actor, specialist_id)
        if not isinstance(direction, str) or not direction.strip() or len(direction) > 4000:
            raise ValueError("Goal direction requires 1-4000 characters")
        if (
            not isinstance(milestones, list)
            or len(milestones) > 100
            or len(canonical(milestones)) > 180000
        ):
            raise ValueError("Goal map requires at most 100 bounded aims")

        def apply(tx, operation):
            goal = self._version(tx.conn, specialist_id, expected_version)
            existing = self._aims(tx.conn, specialist_id)
            by_id = {
                key: r
                for r in existing
                for key in (
                    r["entity_id"],
                    r["payload"].get("milestone_id"),
                    r["payload"].get("id"),
                )
                if key
            }
            by_title = {
                " ".join(r["payload"].get("title", "").split()).casefold(): r for r in existing
            }
            seen, incoming = set(), []
            for raw in milestones:
                item = {"title": raw} if isinstance(raw, str) else raw
                if not isinstance(item, dict):
                    raise ValueError("Each aim must be a title or object")
                key = item.get("milestone_id") or item.get("id") or item.get("map_entity_id")
                title = item.get("title")
                if not isinstance(title, str) or not title.strip() or len(title) > 2000:
                    raise ValueError("An aim title requires 1-2000 characters")
                title = title.strip()
                old = by_id.get(key) if key else by_title.get(" ".join(title.split()).casefold())
                if key and not old:
                    raise ValueError("Unknown aim ID; omit IDs when adding a new aim")
                before = (old or {}).get("payload", {})
                aim_id = (old or {}).get("entity_id") or "new:" + " ".join(title.split()).casefold()
                if aim_id in seen:
                    raise ValueError("Duplicate goal identity/title in the submitted map")
                seen.add(aim_id)
                status = item.get("status", before.get("status", "pending"))
                if status not in {"pending", "in_progress", *PROTECTED}:
                    raise ValueError("Unsupported aim status")
                if status in PROTECTED and status != before.get("status"):
                    raise ValueError(
                        "Completion requires an evidence claim and separate human acceptance"
                    )
                for field in ("completion_claim", "completion_review"):
                    if field in item and item[field] != before.get(field):
                        raise ValueError("Goal editing cannot forge or alter completion evidence")
                focused = item.get("focused", before.get("focused", status == "in_progress"))
                if not isinstance(focused, bool):
                    raise ValueError("Aim focus must be boolean")
                if before.get("status") in PROTECTED:
                    if title != before["title"] or status != before["status"]:
                        raise ValueError(
                            "Accepted or awaiting-acceptance aims cannot be renamed or reopened"
                        )
                    if status == "completed" and focused:
                        raise ValueError("A completed aim cannot be focused")
                payload = {**deepcopy(before), "title": title, "status": status, "focused": focused}
                if not old:
                    payload["milestone_id"] = "mil_" + uuid.uuid4().hex[:20]
                incoming.append((old, payload))
            if actor.kind == "specialist":
                # AI updates are additive; omitted goals survive. Initial AI
                # direction is allowed, later changes require explicit human editing.
                final = [
                    (r, deepcopy(r["payload"])) for r in existing if r["entity_id"] not in seen
                ] + incoming
                clean_direction = (goal or {}).get("payload", {}).get(
                    "direction"
                ) or direction.strip()
            else:
                omitted = [r for r in existing if r["entity_id"] not in seen]
                for row in omitted:
                    if row["status"] in PROTECTED or self._referenced(tx.conn, row, specialist_id):
                        raise ValueError(
                            "Cannot remove accepted/claimed aims or aims referenced by a current task plan"
                        )
                final, clean_direction = incoming, direction.strip()
                for row in omitted:
                    self._write_aim(
                        tx,
                        row,
                        row["payload"],
                        specialist_id=specialist_id,
                        actor=actor,
                        operation=operation,
                        event="aim.removed",
                        deleted=True,
                    )
            if len(final) > 100:
                raise ValueError("Goal map supports at most 100 aims; none were discarded")
            changed = clean_direction != (goal or {}).get("payload", {}).get("direction")
            changed = changed or (actor.kind == "human" and bool(omitted))
            # Preserve existing order for additive AI updates.
            if actor.kind == "specialist":
                final.sort(
                    key=lambda pair: (
                        pair[0] is None,
                        int((pair[0] or {}).get("payload", {}).get("position") or 0),
                    )
                )
            for position, (old, payload) in enumerate(final):
                payload["position"] = position
                if not old or payload != old["payload"]:
                    self._write_aim(
                        tx,
                        old,
                        payload,
                        specialist_id=specialist_id,
                        actor=actor,
                        operation=operation,
                    )
                    changed = True
            version = (
                self._touch(
                    tx, goal, specialist_id, clean_direction, actor=actor, operation=operation
                )
                if changed
                else expected_version
            )
            return {
                "ok": True,
                "operation_id": operation,
                "map_version": version,
                "changed": changed,
                "specialist_instance_id": specialist_id or None,
                "execution_started": False,
            }

        return self._command(
            "update",
            actor=actor,
            request_id=request_id,
            args={
                "specialist_id": specialist_id,
                "direction": direction,
                "milestones": milestones,
                "version": expected_version,
            },
            apply=apply,
        )

    def _aim(self, conn, specialist_id, aim_id):
        rows = self._aims(conn, specialist_id)
        for row in rows:
            if aim_id in {
                row["entity_id"],
                row["payload"].get("milestone_id"),
                row["payload"].get("id"),
            }:
                return row
        raise ValueError("Aim not found in this project's selected Specialist scope")

    def _evidence(self, conn, artifact_ids):
        if (
            not isinstance(artifact_ids, list)
            or not 1 <= len(artifact_ids) <= 50
            or any(not isinstance(i, str) for i in artifact_ids)
        ):
            raise ValueError("Completion requires 1-50 artifact identities, not path claims")
        refs = []
        for key in dict.fromkeys(artifact_ids):
            artifact = self.store._entity(conn, self.project_id, "artifact", key)
            data = (artifact or {}).get("payload", {})
            action_id, run_id = data.get("producer_action_id"), data.get(
                "producer_execution_run_id"
            )
            run = self.store._entity(
                conn, self.project_id, "execution_run", f"{action_id}:{run_id}"
            )
            result = (run or {}).get("payload", {})
            review = result.get("result_digest") or {}
            proof = next(
                (
                    r
                    for r in review.get("evidence", [])
                    if isinstance(r, dict) and r.get("artifact_id") == key
                ),
                None,
            )
            if (
                not artifact
                or artifact["deleted"]
                or data.get("availability") != "available"
                or not action_id
                or not run_id
                or not run
                or run["deleted"]
                or result.get("runtime_active")
                or result.get("status") != "completed"
                or review.get("goal_status") != "met"
                or not proof
                or not matches_reviewed_artifact(self.store, conn, self.project_id, artifact, proof)
            ):
                raise ValueError(
                    "Completion evidence must be a current verified artifact from an exact reviewed successful run"
                )
            task = self.store._entity(conn, self.project_id, "task", action_id)
            from backend.services.files.mapcore_task_files import canonical_task

            if not task or not canonical_task(self.store, conn, self.project_id, action_id):
                raise ValueError(
                    "Completion evidence producer was deleted or merged; resolve its current identity"
                )
            refs.append(
                {
                    "artifact_id": key,
                    "revision": artifact["revision"],
                    "path": data["path"],
                    "action_id": action_id,
                    "execution_run_id": run_id,
                    "run_revision": run["revision"],
                }
            )
        return refs

    def request_completion(
        self,
        *,
        specialist_id,
        aim_id,
        artifact_ids,
        conclusion,
        actor,
        expected_version,
        request_id,
    ):
        self._scope(specialist_id)
        if specialist_id:
            self._authorize(actor, specialist_id)
        if actor.kind != "specialist":
            raise ValueError("The bound Specialist must request aim completion")
        if not isinstance(conclusion, str) or not conclusion.strip() or len(conclusion) > 6000:
            raise ValueError("Explain how the evidence satisfies this aim (1-6000 characters)")

        def apply(tx, operation):
            goal = self._version(tx.conn, specialist_id, expected_version)
            row = self._aim(tx.conn, specialist_id, aim_id)
            if row["status"] not in {"pending", "in_progress"}:
                raise MapCoreConflict("Aim is already awaiting acceptance or completed")
            refs = self._evidence(tx.conn, artifact_ids)
            payload = {
                **deepcopy(row["payload"]),
                "status": "awaiting_user_acceptance",
                "completion_claim": {
                    "claimed_by": "specialist:" + actor.actor_id,
                    "claimed_at": now(),
                    "reason": conclusion.strip(),
                    "evidence": [r["path"] for r in refs],
                    "evidence_refs": refs,
                    "aim_revision": row["revision"],
                    "goal_map_version": expected_version,
                },
                "completion_review": None,
            }
            self._write_aim(
                tx,
                row,
                payload,
                specialist_id=specialist_id,
                actor=actor,
                operation=operation,
                event="aim.completion_requested",
            )
            version = self._touch(
                tx,
                goal,
                specialist_id,
                goal["payload"]["direction"],
                actor=actor,
                operation=operation,
            )
            return {
                "ok": True,
                "operation_id": operation,
                "map_version": version,
                "aim_id": row["entity_id"],
                "status": "awaiting_user_acceptance",
                "human_accepted": False,
            }

        return self._command(
            "claim",
            actor=actor,
            request_id=request_id,
            args={
                "specialist_id": specialist_id,
                "aim_id": aim_id,
                "artifact_ids": artifact_ids,
                "conclusion": conclusion,
                "version": expected_version,
            },
            apply=apply,
        )

    def review(
        self, *, specialist_id="", aim_id, decision, actor, expected_version, request_id, reason=""
    ):
        self._scope(specialist_id)
        if actor.kind != "human" or decision not in {"accept", "reject"}:
            raise ValueError("Only a human may accept or reject an aim")
        if not isinstance(reason, str) or len(reason) > 4000:
            raise ValueError("Review reason must be bounded text")

        def apply(tx, operation):
            goal = self._version(tx.conn, specialist_id, expected_version)
            row = self._aim(tx.conn, specialist_id, aim_id)
            if row["status"] != "awaiting_user_acceptance":
                raise MapCoreConflict("Aim is not awaiting human acceptance")
            claim = row["payload"].get("completion_claim") or {}
            if decision == "accept":
                claimant = str(claim.get("claimed_by") or "")
                if (
                    claimant != "specialist:" + specialist_id
                    if specialist_id
                    else not claimant.startswith("specialist:")
                ):
                    raise ValueError("Aim has no bound Specialist completion claim")
                saved = claim.get("evidence_refs") or []
                refs = self._evidence(tx.conn, [r["artifact_id"] for r in saved])
                if refs != saved:
                    raise MapCoreConflict(
                        "Claim evidence changed; request a new review before accepting"
                    )
            payload = {
                **deepcopy(row["payload"]),
                "status": "completed" if decision == "accept" else "pending",
                "completion_review": {
                    "status": "accepted" if decision == "accept" else "rejected",
                    "reviewed_by": actor.actor_id,
                    "reviewed_at": now(),
                    "reason": reason.strip(),
                },
            }
            if decision == "accept":
                payload["focused"] = False
            self._write_aim(
                tx,
                row,
                payload,
                specialist_id=specialist_id,
                actor=actor,
                operation=operation,
                event="aim.accepted" if decision == "accept" else "aim.rejected",
            )
            version = self._touch(
                tx,
                goal,
                specialist_id,
                goal["payload"]["direction"],
                actor=actor,
                operation=operation,
            )
            return {
                "ok": True,
                "operation_id": operation,
                "aim_id": row["entity_id"],
                "map_version": version,
                "status": payload["status"],
            }

        return self._command(
            "review",
            actor=actor,
            request_id=request_id,
            args={
                "specialist_id": specialist_id,
                "aim_id": aim_id,
                "decision": decision,
                "version": expected_version,
                "reason": reason,
            },
            apply=apply,
        )
