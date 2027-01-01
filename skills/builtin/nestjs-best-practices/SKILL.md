---
name: nestjs-best-practices
description: Use when writing or reviewing NestJS 11 modules, dependency injection, request validation, and API boundaries.
---


# NestJS Best Practices

Comprehensive best practices guide for NestJS applications. 

## When to Apply

Reference these guidelines when:

- Writing new NestJS modules, controllers, or services
- Implementing authentication and authorization
- Reviewing code for architecture and security issues
- Refactoring existing NestJS codebases
- Optimizing performance or database queries
- Building microservices architectures

## Rule Categories by Priority

| Priority | Category | Impact | Prefix |
|----------|----------|--------|--------|
| 1 | Architecture | CRITICAL | `arch-` |
| 2 | Dependency Injection | CRITICAL | `di-` |
| 3 | Error Handling | HIGH | `error-` |
| 4 | Security | HIGH | `security-` |
| 5 | Performance | HIGH | `perf-` |
| 6 | Testing | MEDIUM-HIGH | `test-` |
| 7 | Database & ORM | MEDIUM-HIGH | `db-` |
| 8 | API Design | MEDIUM | `api-` |
| 9 | Microservices | MEDIUM | `micro-` |
| 10 | DevOps & Deployment | LOW-MEDIUM | `devops-` |

## Quick Reference

### 1. Architecture (CRITICAL)

- `arch-avoid-circular-deps` - Avoid circular module dependencies
- `arch-feature-modules` - Organize by feature, not technical layer
- `arch-module-sharing` - Proper module exports/imports, avoid duplicate providers
- `arch-single-responsibility` - Focused services over "god services"

### 2. Dependency Injection (CRITICAL)

- `di-prefer-constructor-injection` - Constructor over property injection
- `di-scope-awareness` - Understand singleton/request/transient scopes
- `di-use-interfaces-tokens` - Use injection tokens for interfaces

### 3. Error Handling (HIGH)

- `error-throw-http-exceptions` - Use NestJS HTTP exceptions

### 4. Security (HIGH)

- `security-validate-all-input` - Validate with class-validator

### 5. Performance (HIGH)


### 6. Testing (MEDIUM-HIGH)


### 7. Database & ORM (MEDIUM-HIGH)


### 8. API Design (MEDIUM)

- `api-use-dto-serialization` - DTO and response serialization
- `api-use-pipes` - Input transformation with pipes

### 9. Microservices (MEDIUM)


### 10. DevOps & Deployment (LOW-MEDIUM)



## How to Use

Read the corresponding file in `rules/` for each retained rule.
