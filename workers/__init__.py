"""Leave background workers.

Each worker receives a session factory from its caller. Nothing in this
package opens ``DATABASE_URL`` or is mounted on the FastAPI application.
"""
