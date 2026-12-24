# Reference AWS infrastructure for ResolveOps AI.
# NOT PROVISIONED anywhere during development (no paid infra without explicit
# authorization). Plan/apply requires credentials and a review of the cost
# estimate in docs/implementation/cost-roi.md.

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

variable "aws_region" {
  default = "us-east-1"
}

variable "environment" {
  default = "staging"
}

provider "aws" {
  region = var.aws_region
}

module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 5.0"

  name = "resolveops-${var.environment}"
  cidr = "10.0.0.0/16"

  azs             = ["${var.aws_region}a", "${var.aws_region}b"]
  private_subnets = ["10.0.1.0/24", "10.0.2.0/24"]
  public_subnets  = ["10.0.101.0/24", "10.0.102.0/24"]

  enable_nat_gateway = true
  single_nat_gateway = true # staging cost control; prod: one per AZ
}

# --- ECR: container registry -------------------------------------------------

resource "aws_ecr_repository" "backend" {
  name                 = "resolveops-backend"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = var.environment != "prod"

  image_scanning_configuration {
    scan_on_push = true
  }
}

# --- RDS Postgres (+ pgvector) ----------------------------------------------

resource "aws_db_subnet_group" "main" {
  name       = "resolveops-${var.environment}"
  subnet_ids = module.vpc.private_subnets
}

resource "aws_security_group" "db" {
  name   = "resolveops-db-${var.environment}"
  vpc_id = module.vpc.vpc_id

  ingress {
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [aws_security_group.backend.id]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_db_instance" "postgres" {
  identifier             = "resolveops-${var.environment}"
  engine                 = "postgres"
  engine_version         = "16.3"
  instance_class         = var.environment == "prod" ? "db.r6g.large" : "db.t4g.small"
  allocated_storage      = 20
  max_allocated_storage  = 200
  db_name                = "resolveops"
  username               = "resolveops"
  password               = var.environment == "prod" ? null : "CHANGE_ME" # prod: manage_master_user_password
  manage_master_user_password = var.environment == "prod"
  db_subnet_group_name   = aws_db_subnet_group.main.name
  vpc_security_group_ids = [aws_security_group.db.id]
  multi_az               = var.environment == "prod"
  storage_encrypted      = true
  backup_retention_period = 7
  skip_final_snapshot    = var.environment != "prod"
  deletion_protection    = var.environment == "prod"
}

# --- Secrets -----------------------------------------------------------------

resource "aws_secretsmanager_secret" "jwt" {
  name                    = "resolveops/${var.environment}/jwt-secret"
  recovery_window_in_days = var.environment == "prod" ? 30 : 0
}

# --- ECS Fargate -------------------------------------------------------------

resource "aws_security_group" "backend" {
  name   = "resolveops-backend-${var.environment}"
  vpc_id = module.vpc.vpc_id

  ingress {
    from_port       = 8000
    to_port         = 8000
    protocol        = "tcp"
    security_groups = [aws_security_group.alb.id]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group" "alb" {
  name   = "resolveops-alb-${var.environment}"
  vpc_id = module.vpc.vpc_id

  ingress {
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_lb" "main" {
  name               = "resolveops-${var.environment}"
  internal           = false
  load_balancer_type = "application"
  security_groups    = [aws_security_group.alb.id]
  subnets            = module.vpc.public_subnets
}

resource "aws_lb_target_group" "backend" {
  name        = "resolveops-backend"
  port        = 8000
  protocol    = "HTTP"
  vpc_id      = module.vpc.vpc_id
  target_type = "ip"

  health_check {
    path                = "/health"
    healthy_threshold   = 2
    unhealthy_threshold = 3
    interval            = 30
  }

  # canary: separate listener rule with weight 10 when shadow testing
}

resource "aws_ecs_cluster" "main" {
  name = "resolveops-${var.environment}"

  setting {
    name  = "containerInsights"
    value = "enabled"
  }
}

resource "aws_iam_role" "task_execution" {
  name = "resolveops-ecs-exec-${var.environment}"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action = "sts:AssumeRole"
      Effect = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.task_execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role_policy" "secrets" {
  role   = aws_iam_role.task_execution.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue"]
      Resource = [aws_secretsmanager_secret.jwt.arn]
    }]
  })
}

resource "aws_ecs_task_definition" "backend" {
  family                   = "resolveops-backend"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.environment == "prod" ? "1024" : "512"
  memory                   = var.environment == "prod" ? "2048" : "1024"
  execution_role_arn       = aws_iam_role.task_execution.arn

  container_definitions = jsonencode([
    {
      name      = "backend"
      image     = "${aws_ecr_repository.backend.repository_url}:latest"
      essential = true
      portMappings = [{ containerPort = 8000 }]
      environment = [
        { name = "DATABASE_URL", value = "postgresql+asyncpg://resolveops@${aws_db_instance.postgres.endpoint}:5432/resolveops" },
        { name = "ENVIRONMENT", value = var.environment },
      ]
      secrets = [
        { name = "JWT_SECRET", valueFrom = aws_secretsmanager_secret.jwt.arn },
      ]
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          "awslogs-group"         = "/resolveops/backend"
          "awslogs-region"        = var.aws_region
          "awslogs-stream-prefix" = "ecs"
        }
      }
      healthCheck = {
        command    = ["CMD-SHELL", "python -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')\""]
        interval   = 30
        retries    = 3
        timeout    = 5
      }
    }
  ])
}

resource "aws_ecs_service" "backend" {
  name            = "resolveops-backend"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.backend.arn
  desired_count   = var.environment == "prod" ? 3 : 1
  launch_type     = "FARGATE"

  network_configuration {
    subnets         = module.vpc.private_subnets
    security_groups = [aws_security_group.backend.id]
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.backend.arn
    container_name   = "backend"
    container_port   = 8000
  }

  # deployment circuit breaker + automatic rollback
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
}

resource "aws_cloudwatch_log_group" "backend" {
  name              = "/resolveops/backend"
  retention_in_days = 30
}

# --- Outputs -----------------------------------------------------------------

output "alb_dns" {
  value = aws_lb.main.dns_name
}

output "ecr_url" {
  value = aws_ecr_repository.backend.repository_url
}
