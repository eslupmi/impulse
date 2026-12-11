from typing import TYPE_CHECKING

from jinja2 import TemplateError

from app.config.validation import InhibitRule
from app.http_client.errors import MESSENGER_TRANSPORT_ERRORS
from app.incident.freeze import MAINTENANCE_PARENT_SENTINEL, FreezeSource
from app.incident.incident import remove_freeze_source
from app.inhibition.rule import InhibitionRule
from app.logging import logger
from app.queue.presentation import present

_INACTIVE_INHIBITION_STATUSES = frozenset({'resolved', 'closed', 'deleted'})

if TYPE_CHECKING:
    from app.im.application import Application
    from app.incident.incident import Incident
    from app.incident.incidents import Incidents
    from app.maintenance.manager import MaintenanceManager
    from app.queue.queue import AsyncQueue


class InhibitionManager:
    """Manages inhibition rules and tracks source/target incidents.
    
    This class implements AlertManager-style inhibition for Impulse incidents.
    Unlike AlertManager which just mutes alerts, Impulse freezes target incidents
    and tracks parent/child relationships.
    """
    __slots__ = ['application', 'incidents', 'maintenance_manager', 'queue', 'rules', 'sources', 'targets']
    
    def __init__(self, rules: list[InhibitRule], incidents: 'Incidents', application: 'Application', 
                 queue: 'AsyncQueue'):
        self.incidents = incidents
        self.application = application
        self.queue = queue
        self.maintenance_manager: MaintenanceManager | None = None
        self._init_rules(rules)

    def attach_maintenance_manager(self, maintenance_manager: 'MaintenanceManager'):
        self.maintenance_manager = maintenance_manager
    
    async def handle_closed(self, incident: 'Incident'):
        if not self.rules:
            return
        
        for rule_idx in range(len(self.rules)):
            if incident.uniq_id in self.sources[rule_idx]:
                await self._cleanup_source(incident)
                self.sources[rule_idx].discard(incident.uniq_id)
            
            if incident.uniq_id in self.targets[rule_idx] and not incident.is_frozen:
                self.targets[rule_idx].discard(incident.uniq_id)
    
    async def handle_resolved(self, incident: 'Incident'):
        if not self.rules:
            return

        for rule_idx in range(len(self.rules)):
            if incident.uniq_id in self.sources[rule_idx]:
                await self._cleanup_source(incident)
    
    async def process_incident(self, incident: 'Incident'):
        if not self.rules:
            return
        
        for rule_idx, rule in enumerate(self.rules):
            await self._process_incident_for_rule(incident, rule_idx, rule)
    
    def reload_rules(self, rules: list[InhibitRule]):
        logger.info("Reloading inhibition rules")
        self._init_rules(rules)
        self.restore_from_incidents()
        logger.info("Inhibition rules reloaded")
    
    def restore_from_incidents(self):
        if not self.rules:
            return
            
        logger.debug("Restoring inhibition state from active incidents")
        
        for uniq_id in self.incidents.active_map.values():
            incident = self.incidents.uniq_ids.get(uniq_id)
            if not incident:
                continue
            
            for rule_idx, rule in enumerate(self.rules):
                if rule.is_source(incident):
                    self.sources[rule_idx].add(incident.uniq_id)
                    logger.debug("Restored source incident", 
                               extra={'uniq_id': incident.uniq_id, 'rule_idx': rule_idx,
                                     'status': incident.status, 'childs': len(incident.childs)})
                
                if rule.is_target(incident):
                    self.targets[rule_idx].add(incident.uniq_id)
                    logger.debug("Restored target incident",
                               extra={'uniq_id': incident.uniq_id, 'rule_idx': rule_idx,
                                     'status': incident.status, 'parents': len(incident.parents)})
        
        logger.debug("Inhibition state restoration complete",
                   extra={'sources_count': sum(len(s) for s in self.sources.values()),
                         'targets_count': sum(len(t) for t in self.targets.values())})

    async def reconcile_orphans(self):
        """Drop stale inhibition parents/childs left after mid-lifecycle restarts."""
        for incident in self.incidents.uniq_ids.values():
            orphan_parents = [
                parent_id for parent_id in incident.parents
                if parent_id != MAINTENANCE_PARENT_SENTINEL
                and not self._is_active_inhibition_parent(parent_id)
            ]
            if not orphan_parents:
                continue

            for parent_id in orphan_parents:
                incident.remove_freeze_parent(parent_id)
                parent = self.incidents.uniq_ids.get(parent_id)
                if parent and incident.uniq_id in parent.childs:
                    parent.childs.remove(incident.uniq_id)
                    parent.dump()
                logger.info(
                    "Removed orphan inhibition parent",
                    extra={'uuid': incident.uuid, 'parent': parent_id},
                )

            if await self._unfreeze_target_if_no_parents(incident):
                await present(self._refresh_message, incident)

        self._prune_stale_children()

    def _prune_stale_children(self):
        for incident in self.incidents.uniq_ids.values():
            stale_childs = [
                child_id for child_id in incident.childs
                if child_id not in self.incidents.uniq_ids
                or incident.uniq_id not in self.incidents.uniq_ids[child_id].parents
            ]
            if not stale_childs:
                continue
            for child_id in stale_childs:
                incident.childs.remove(child_id)
            incident.dump()
            logger.info(
                "Pruned stale inhibition childs",
                extra={'uuid': incident.uuid, 'childs': stale_childs},
            )

    async def restore_relationships(self):
        """Reapply active relationships if a process stopped after persisting its source status."""
        for index, rule in enumerate(self.rules):
            for uniq_id in self.sources[index]:
                if self._is_active_inhibition_parent(uniq_id):
                    await self._freeze_matching_targets(
                        self.incidents.uniq_ids[uniq_id], self.targets[index], rule, incident_is_target=False,
                    )
    
    def would_be_inhibited(self, incident: 'Incident') -> bool:
        if not self.rules:
            return False
        
        for rule_idx, rule in enumerate(self.rules):
            if not rule.is_target(incident):
                continue
            
            for source_uniq_id in self.sources[rule_idx]:
                source = self.incidents.uniq_ids.get(source_uniq_id)
                if not source:
                    continue
                
                if rule.equal_labels_match(source, incident) and source.status != 'resolved':
                    return True
        
        return False

    ### PRIVATE METHODS ###

    async def _cleanup_source(self, source: 'Incident'):
        changed_targets = []
        for child_uniq_id in source.childs:
            target = self.incidents.uniq_ids.get(child_uniq_id)
            if not target:
                continue
            
            if source.uniq_id in target.parents:
                target.remove_freeze_parent(source.uniq_id)
                logger.debug("Removed parent from target",
                           extra={'source_uniq_id': source.uniq_id, 'target_uniq_id': target.uniq_id})
            
            if await self._unfreeze_target_if_no_parents(target):
                changed_targets.append(target)

        source.childs.clear()
        source.dump()
        for target in changed_targets:
            await present(self._refresh_message, target)

    async def _freeze_matching_targets(
        self,
        incident: 'Incident',
        candidates: set[str],
        rule: InhibitionRule,
        incident_is_target: bool
    ):
        changed_targets = []
        for candidate_uniq_id in candidates:
            if candidate_uniq_id == incident.uniq_id:
                continue

            candidate = self.incidents.uniq_ids.get(candidate_uniq_id)
            if not candidate:
                continue

            if incident_is_target:
                source, target = candidate, incident
            else:
                source, target = incident, candidate

            if rule.equal_labels_match(source, target) and source.status != 'resolved' and await self._freeze_target(source, target):
                changed_targets.append(target)
        return changed_targets
    
    async def _freeze_target(self, source: 'Incident', target: 'Incident'):
        if source.uniq_id in target.parents:
            return False
        
        if target.uniq_id not in source.childs:
            source.childs.append(target.uniq_id)
            source.dump()
        
        target.freeze_by_inhibition(source.uniq_id)
        await self.queue.delete_by_id(target.uniq_id, delete_steps=True, delete_status=False)
        
        logger.info("Target frozen by inhibition",
                   extra={'source_uniq_id': source.uniq_id, 'target_uniq_id': target.uniq_id})
        return True

    def _init_rules(self, rules: list[InhibitRule]):
        self.rules: list[InhibitionRule] = [
            InhibitionRule(
                source_matchers=rule.source_matchers,
                target_matchers=rule.target_matchers,
                equal_labels=rule.equal
            )
            for rule in rules
        ]
        self.sources: dict[int, set[str]] = {i: set() for i in range(len(self.rules))}
        self.targets: dict[int, set[str]] = {i: set() for i in range(len(self.rules))}

    async def _process_incident_for_rule(self, incident: 'Incident', rule_idx: int, rule: InhibitionRule):
        if rule.is_target(incident):
            self.targets[rule_idx].add(incident.uniq_id)
            for target in await self._freeze_matching_targets(
                incident, self.sources[rule_idx], rule, incident_is_target=True
            ):
                if target.ts:
                    await present(self._refresh_message, target)
        if rule.is_source(incident):
            self.sources[rule_idx].add(incident.uniq_id)
            targets = await self._freeze_matching_targets(
                incident, self.targets[rule_idx], rule, incident_is_target=False
            )
            for target in targets:
                if target.ts:
                    await present(self._refresh_message, target)
            if targets and self.application.provider.descriptor.refresh_inhibition_source:
                await present(self._refresh_message, incident)

    def _is_active_inhibition_parent(self, parent_uniq_id: str) -> bool:
        parent = self.incidents.uniq_ids.get(parent_uniq_id)
        return parent is not None and parent.status not in _INACTIVE_INHIBITION_STATUSES

    async def _unfreeze_target_if_no_parents(self, target: 'Incident') -> bool:
        remaining_inhibition_parents = [
            parent for parent in target.parents if parent != MAINTENANCE_PARENT_SENTINEL
        ]
        if remaining_inhibition_parents:
            return False

        if MAINTENANCE_PARENT_SENTINEL in target.parents:
            logger.info(
                "Inhibition released; reconciling maintenance",
                extra={'uniq_id': target.uniq_id},
            )
            if self.maintenance_manager is not None:
                await self.maintenance_manager.reconcile_incident(target, update_message=False)
            return True

        if not target.is_frozen:
            logger.info("Target has no more parents - releasing inhibition", extra={'uniq_id': target.uniq_id})
            await remove_freeze_source(target, self.queue, source=FreezeSource.PARENT)
            return True
        return False

    async def _refresh_message(self, incident: 'Incident'):
        try:
            await self.application.update_incident_message(incident)
        except MESSENGER_TRANSPORT_ERRORS + (RuntimeError, TemplateError) as error:
            logger.warning("Failed to update inhibition message", extra={'uniq_id': incident.uniq_id, 'error': str(error)})
