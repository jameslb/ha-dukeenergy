"""API for Duke Energy bound to Home Assistant OAuth."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from aiodukeenergy import AbstractDukeEnergyAuth, DukeEnergyAuthError
from aiohttp import ClientResponseError
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import UpdateFailed

if TYPE_CHECKING:
    import aiohttp
    from homeassistant.helpers.config_entry_oauth2_flow import OAuth2Session

_LOGGER = logging.getLogger(__name__)


class DukeEnergyAuth(AbstractDukeEnergyAuth):
    """Provide Duke Energy authentication tied to an OAuth2 based config entry."""

    def __init__(
        self,
        websession: aiohttp.ClientSession,
        oauth_session: OAuth2Session,
    ) -> None:
        """Initialize Duke Energy auth."""
        super().__init__(websession)
        self._oauth_session = oauth_session

        # If id_token provided, decode to populate email/internal_user_id
        if self._oauth_session.token["id_token"]:
            self._update_user_info_from_token(self._oauth_session.token["id_token"])

    async def async_get_id_token(self) -> str:
        """Return a valid ID token."""
        try:
            await self._oauth_session.async_ensure_token_valid()
        except ConfigEntryAuthFailed as err:
            # A rejected refresh may also be a ClientResponseError.
            msg = "Duke Energy token refresh rejected"
            raise DukeEnergyAuthError(msg) from err
        except ConfigEntryNotReady as err:
            msg = "Duke Energy token refresh unavailable, will retry"
            raise UpdateFailed(msg) from err
        except ClientResponseError as err:
            if err.status in {400, 401}:
                msg = "Duke Energy token refresh rejected"
                raise DukeEnergyAuthError(msg) from err
            msg = "Duke Energy token refresh unavailable, will retry"
            raise UpdateFailed(msg) from err
        except (KeyError, ValueError) as err:
            msg = "Duke Energy returned an invalid identity token"
            raise DukeEnergyAuthError(msg) from err
        return self._oauth_session.token["id_token"]
