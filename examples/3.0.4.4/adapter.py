"""Copy into the private v3044 bundle and connect the verified generated classes."""
from cxop.v3044 import VERSION, unpack


class Central3044:
    version = VERSION
    unpack = staticmethod(unpack)
    # Set envelope to the generated CloudEvent class. Add separate decoder modules
    # to routes[stream][exact_event_type] = Route(generated_class, observations).
    # AP routes use "ap-monitoring" for v1 and "ap-monitoring-v1alpha1" for the alpha pilot.
    # For verified alpha PortStat/APSystemStat events use port_observations and
    # system_observations from cxop.ap_measurements. Confirm cumulative byte semantics.
    # Route the verified alert event to AlertStreamingMessage; cxop.alerts handles
    # the decoded message when the Loki sink is configured.
    envelope = None  # Replace with the reviewed generated class before activation.
    routes = {}


release = Central3044()
