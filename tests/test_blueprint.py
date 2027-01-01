from pathlib import Path

from homeassistant.components.automation.config import AUTOMATION_BLUEPRINT_SCHEMA
from homeassistant.components.blueprint.models import Blueprint
from homeassistant.util.yaml import load_yaml

PATH = Path(__file__).parent.parent / "blueprints/automation/basip/doorbell_notification.yaml"


async def test_blueprint(hass):
    blueprint = Blueprint(load_yaml(PATH), path="x", expected_domain="automation", schema=AUTOMATION_BLUEPRINT_SCHEMA)
    assert blueprint.validate() is None
