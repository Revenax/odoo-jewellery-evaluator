# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
# Website: https://www.revenax.com

from . import sentry_setup

sentry_setup.init_sentry()

from . import (  # noqa: E402
    controllers,
    models,
)

