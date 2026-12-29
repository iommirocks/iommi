# Production-like settings for the benchmarks: no DEBUG, no dev tool middleware, cached templates.

import os

SECRET_KEY = 'benchmarks'

DEBUG = False

# Benchmark the native extension: IOMMI_EXPERIMENTAL_RUST=1 make benchmark (build it first with rust/build.py)
IOMMI_EXPERIMENTAL_RUST = os.environ.get('IOMMI_EXPERIMENTAL_RUST') == '1'

ALLOWED_HOSTS = ['*']

INSTALLED_APPS = [
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'iommi',
    'benchmarks',
]

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'APP_DIRS': True,
        'OPTIONS': {
            'debug': False,
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': ':memory:',
    }
}

DEFAULT_AUTO_FIELD = 'django.db.models.AutoField'

USE_TZ = True

LANGUAGE_CODE = 'en-us'

STATIC_URL = '/static/'

IOMMI_DEFAULT_STYLE = 'bootstrap5'
