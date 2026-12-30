# Reference

Import the names on this page from `anydi`. A `/` in a signature marks the
parameters before it as positional only. Pass parameters after a bare `*`
by keyword. See [compatibility](usage/project-checks.md#compatibility) for
the versioning and deprecation policy.

## Container

::: anydi.Container

::: anydi.import_container

## Diagnostics

::: anydi.Diagnostic

## Markers

`Provide` annotates a parameter with the type to resolve. `Inject` is the
default marker for a parameter that carries its type in the annotation.

::: anydi.Provide

::: anydi.Inject

## Scope decorators

Each of these marks a class as provided in one scope, so
[auto-registration](usage/providers/auto-registration.md) can pick it up
without a provider function.

::: anydi.singleton

::: anydi.transient

::: anydi.request

::: anydi.provided

## Providers and modules

::: anydi.provider

::: anydi.Provider

::: anydi.Module

::: anydi.injectable

## The global container

One container the whole application reaches by import, covered in
[Global Container](usage/global-container.md).

::: anydi.create_global_container

::: anydi.set_global_container

::: anydi.get_global_container

::: anydi.get_global_container_or_none

::: anydi.reset_global_container

::: anydi.global_ref

## Types

::: anydi.Scope
