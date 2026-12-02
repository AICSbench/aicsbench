FROM composer:2.9.5 AS composer
FROM php:8.5.12-cli-bookworm

RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends git unzip libicu-dev libonig-dev libpq-dev \
 && docker-php-ext-install -j"$(nproc)" intl mbstring pdo_pgsql pgsql \
 && rm -rf /var/lib/apt/lists/*

COPY --from=composer /usr/bin/composer /usr/local/bin/composer
ENV COMPOSER_NO_INTERACTION=1
WORKDIR /workspace
