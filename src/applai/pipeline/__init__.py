"""What runs after what (ADR 0018): the one package above the stages that names the order. A stage
imports no stage above it; its caller hands it what follows. The API, the supervisor and the
demo start a stage through this package."""
