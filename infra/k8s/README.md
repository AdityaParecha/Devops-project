# Kubernetes + Helm + HPA Deployment (`aiops-shop`)

Deploys the three-tier Nimbus Demo Shop (`devops-demo-app` + `postgres` StatefulSet) with `HorizontalPodAutoscaler` (`minReplicas: 1`, `maxReplicas: 5`, target CPU 50%, Memory 75%).

## Option A: Deploy with Helm (recommended for k3s / EKS / kind)
```bash
# Load local Podman/Docker image into kind (if using kind)
# kind load docker-image devops-demo-shop-app:latest

helm upgrade --install aiops-shop ./infra/k8s/helm/aiops-shop \
  --namespace aiops-shop --create-namespace
```

## Option B: Deploy with plain `kubectl` (no Helm required)
```bash
kubectl apply -f infra/k8s/manifests/all-in-one.yaml
kubectl -n aiops-shop get pods,svc,hpa
```

## Verify HPA Autoscaling under Load
```bash
kubectl -n aiops-shop get hpa -w
```
With 30+ active users hitting `/api/products`, `/api/orders`, and `/api/fault/cpu`, Kubernetes HPA scales `devops-demo-app` from 1 up to 5 replicas automatically.

## Enable Kubernetes Mode in the AI Agent
Set in `devops-monitoring/.env`:
```env
CONTAINER_RUNTIME=k8s
K8S_NAMESPACE=aiops-shop
```
