"""Provider integrity assessment (Provider Integrity Center, section 3).

An assessment reads product data and a provider's retained raw bytes, compares the
stored, raw and independent values of every record in the provider's population and
writes one ``provider_integrity_assessments`` row with its findings. It never writes
product data. ``policies`` loads and registers the versioned policy, ``checks`` holds
the rule-based checks, ``engine`` derives outcomes, metrics and health and persists a
run, and ``openfootball`` builds the OpenFootball population, including the ``TRIAL``
of an upstream revision that is not imported.
"""
