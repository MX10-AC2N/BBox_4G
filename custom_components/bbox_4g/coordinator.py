"""Coordonnateur de données de l'intégration « Bbox ».

Il interroge la box à intervalle régulier, gère la reconnexion automatique
quand la session Huawei expire et lève ``ConfigEntryAuthFailed`` pour que
Home Assistant redemande le mot de passe si les identifiants sont refusés.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .bbox_api import BboxAuthError, BboxError
from .const import (
    CONF_DASHBOARDS,
    CONF_DEVICE_NAMES,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .dashboard import async_write_dashboard

#: Nombre de cycles d'absence avant de supprimer les entités d'un appareil.
DISPARITION_SEUIL = 3

_LOGGER = logging.getLogger(__name__)


class BboxCoordinator(DataUpdateCoordinator):
    """Récupère l'état de la box et le partage entre les plates-formes."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: Any
    ) -> None:
        interval = int(
            entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        )
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{entry.entry_id[:8]}",
            update_interval=timedelta(seconds=interval),
        )
        self.entry = entry
        self.client = client
        # Identifiant du DeviceEntry parent « Bbox », créé avant le setup
        # des plateformes dans __init__.async_setup_entry.
        self.box_device_id: str | None = None
        # Nombre de cycles pendant lesquels un appareil est absent de la
        # table de la box. On n'enlève ses entités qu'après plusieurs cycles
        # d'absence : une lecture incomplète (table qui échoue) ne doit pas
        # faire disparaître les entités.
        self._absent: dict[str, int] = {}
        self._known: set[str] = set()
        self._vanished: frozenset[str] = frozenset()
        # Signature de la liste d'appareils : sert à ne réécrire le tableau
        # de bord que lorsqu'elle change.
        self._dashboard_signature: tuple[tuple[str, str], ...] = ()
        # Le minuteur et la tâche d'écriture doivent être maîtrisés par le
        # coordinateur afin qu'aucun travail différé ne survive au déchargement.
        self._dashboard_write_unsub = None
        self._dashboard_write_task: asyncio.Task[None] | None = None
        self._stopped = False

    async def _async_update_data(self) -> dict[str, Any]:
        """Lit l'état de la box (dans l'exécuteur pour ne pas bloquer)."""
        try:
            data = await self.hass.async_add_executor_job(self._read_state)
        except BboxAuthError as err:
            # Les identifiants sont refusés : Home Assistant va proposer
            # de ressaisir le mot de passe.
            raise ConfigEntryAuthFailed(str(err)) from err
        except BboxError as err:
            # Panne temporaire (session expirée, box injoignable…) : on
            # signale l'indisponibilité sans demander de mot de passe.
            raise UpdateFailed(str(err)) from err
        # Custom names chosen in the options replace the router's names.
        aliases = (self.entry.options or {}).get(CONF_DEVICE_NAMES) or {}
        if aliases:
            for device in data.get("devices", []):
                alias = aliases.get(str(device.get("mac", "")).lower())
                if alias:
                    device["name"] = alias
        self._vanished = self._compute_vanished(
            {str(d.get("mac", "")).lower() for d in data.get("devices", [])}
        )
        await self._async_update_dashboard(data)
        return data

    def _compute_vanished(self, macs: set[str]) -> frozenset[str]:
        """Appareils disparus de la box depuis plusieurs cycles.

        Un appareil qui disparaît puis revient est remis à zéro : seule une
        absence répétée compte.
        """
        absents = self._absent
        # Tous les appareils vus sont suivis, disparus compris.
        self._known |= set(macs)
        for mac in self._known:
            if mac in macs:
                absents.pop(mac, None)
            else:
                absents[mac] = absents.get(mac, 0) + 1
        return frozenset(
            mac for mac, nombre in absents.items() if nombre >= DISPARITION_SEUIL
        )

    async def _async_update_dashboard(self, data: dict[str, Any]) -> None:
        """Régénère le tableau de bord si la liste d'appareils a changé."""
        options = getattr(self.entry, "options", {}) or {}
        if not options.get(CONF_DASHBOARDS):
            # L'écriture automatique est facultative : par défaut on ne
            # touche pas aux tableaux de bord de l'utilisateur.
            return
        devices = data.get("devices", [])
        signature = tuple(
            (str(d.get("mac", "")), str(d.get("name", ""))) for d in devices
        )
        if signature == self._dashboard_signature:
            return
        self._dashboard_signature = signature

        if self._stopped:
            return

        async def _write() -> None:
            try:
                await async_write_dashboard(self.hass, devices)
            except Exception as err:  # pragma: no cover - defensive
                _LOGGER.warning("Unable to update the dashboard: %s", err)
            finally:
                if self._dashboard_write_task is asyncio.current_task():
                    self._dashboard_write_task = None

        def _start_write(_now: Any) -> None:
            # Le callback du minuteur a été consommé : seule la tâche reste
            # éventuellement active et elle est suivie séparément.
            self._dashboard_write_unsub = None
            if self._stopped:
                return
            self._dashboard_write_task = self.hass.async_create_task(
                _write(), name=f"{DOMAIN} dashboard write"
            )

        # Une nouvelle signature remplace une écriture encore en attente.
        if self._dashboard_write_unsub is not None:
            self._dashboard_write_unsub()
        # Leave time for the platforms to create the entities of new devices.
        self._dashboard_write_unsub = async_call_later(
            self.hass, 20, _start_write
        )

    async def async_stop(self) -> None:
        """Annule tout travail différé avant le déchargement."""
        self._stopped = True
        if self._dashboard_write_unsub is not None:
            self._dashboard_write_unsub()
            self._dashboard_write_unsub = None

        task = self._dashboard_write_task
        if task is not None:
            if not task.done():
                task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            finally:
                if self._dashboard_write_task is task:
                    self._dashboard_write_task = None

    def _read_state(self) -> dict[str, Any]:
        """Lecture réelle de l'état."""
        return self.client.state()

    async def async_reconnect(self) -> None:
        """Force l'ouverture d'une nouvelle session sur la box."""
        await self.hass.async_add_executor_job(self.client.reconnect)
        await self.async_request_refresh()

    # -- raccourcis ---------------------------------------------------------

    @property
    def vanished(self) -> frozenset[str]:
        """MAC des appareils disparus de la box (entités à supprimer)."""
        return self._vanished

    @property
    def devices(self) -> list[dict[str, Any]]:
        """Liste des appareils connus."""
        return list((self.data or {}).get("devices", []))

    def device_by_mac(self, mac: str) -> dict[str, Any] | None:
        """Retourne un appareil par son adresse MAC."""
        mac = (mac or "").lower()
        for device in self.devices:
            if device.get("mac", "").lower() == mac:
                return device
        return None
