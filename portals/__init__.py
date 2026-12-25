from .linkedin import LinkedIn
from .naukri import Naukri

# To add another job portal, subclass BasePortal and register it here.
PORTALS = {
    "linkedin": LinkedIn,
    "naukri": Naukri,
}
