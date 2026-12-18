FROM rust:1.100.1-bookworm

# The Laravel CLI (`laravel new --rust`) downloads this starter app and then runs
# `npm install`. These API tasks need no frontend, so the image fetches the same
# starter without Node.js. v0.3.0 of laravel/rust, checked by its archive hash.
ARG STARTER_COMMIT=fbfe5334914f8dcb3808d6ca4233a80dc5bbc2a2
ARG STARTER_SHA256=1acc2649098ac1e56a4ab83673f2ab6a23db76d1da05a785c3618de5e32cfeb7

WORKDIR /opt/laravel-rust-starter

COPY --chmod=644 Cargo.lock /tmp/Cargo.lock

# The starter asks for laravel-rust "0.3" without a lockfile. Pin the framework
# exactly and resolve every other crate from the committed Cargo.lock.
RUN curl -fsSL --retry 3 -o /tmp/starter.tar.gz \
      "https://github.com/laravel/rust/archive/${STARTER_COMMIT}.tar.gz" \
 && echo "${STARTER_SHA256}  /tmp/starter.tar.gz" | sha256sum -c - \
 && tar -xzf /tmp/starter.tar.gz --strip-components=1 \
 && rm /tmp/starter.tar.gz \
 && sed -i 's/^laravel-rust = { version = "0.3",/laravel-rust = { version = "=0.3.0",/' Cargo.toml \
 && grep -q '^laravel-rust = { version = "=0.3.0",' Cargo.toml \
 && mv /tmp/Cargo.lock Cargo.lock \
 && chmod -R a+rX /opt/laravel-rust-starter

# The starter's writing-laravel-rust-apps skill reads Markdown docs from the
# laravel-rust crate. Install the matching docs at a fixed path for agents.
ARG FRAMEWORK_COMMIT=e67594d1f2f941b69cd873c1f20aee96cce907c7
ARG FRAMEWORK_SHA256=03602404c9e113d08ca9a3d5753f00ab3de6b5422fb128bc5742bc7b69bfc730
RUN curl -fsSL --retry 3 -o /tmp/framework.tar.gz \
      "https://github.com/laravel/rust-framework/archive/${FRAMEWORK_COMMIT}.tar.gz" \
 && echo "${FRAMEWORK_SHA256}  /tmp/framework.tar.gz" | sha256sum -c - \
 && mkdir /opt/laravel-rust-docs \
 && tar -xzf /tmp/framework.tar.gz -C /opt/laravel-rust-docs --strip-components=2 \
      "rust-framework-${FRAMEWORK_COMMIT}/docs" \
 && rm /tmp/framework.tar.gz \
 && test -f /opt/laravel-rust-docs/documentation.md

# Compile the dependencies for both profiles into a shared build directory so a
# copy of the starter in /workspace only compiles the application crate. The
# agent runs as an unprivileged user that must write to the cache and registry.
ENV CARGO_BUILD_BUILD_DIR=/usr/local/cargo/build/laravel-rust
RUN cargo build --locked \
 && cargo build --locked --release \
 && rm -rf target \
 && chmod -R a+rwX "$CARGO_HOME"

WORKDIR /workspace
