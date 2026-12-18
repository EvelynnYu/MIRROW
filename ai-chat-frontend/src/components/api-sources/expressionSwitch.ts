import type { ApiConfig } from './apiSourcesApi';
import { credentialReady } from './sourceCredentials';

export const expressionChoices = [
  { id: 'direct_flash', label: 'DS Flash' },
  { id: 'direct_pro', label: 'DS Pro' },
];

export function expressionSource(config: ApiConfig, sourceId: string) {
  const station = config.stations.find(s => s.models.some(m => m.id === sourceId));
  const model = station?.models.find(m => m.id === sourceId);
  return { station, model };
}

export function expressionAvailable(config: ApiConfig, sourceId: string, routes: string[]) {
  const { station, model } = expressionSource(config, sourceId);
  return routes.length > 0 && !!station?.enabled && credentialReady(station) && !!model?.enabled
    && routes.every(route => !model.allowed_nodes?.length || model.allowed_nodes.includes(route));
}

// A bulk CLI switch can replace the expression-only first entry of an inherited
// policy. Each node keeps its own fallback sources.
export function selectExpression(config: ApiConfig, sourceId: string, routes: string[]): ApiConfig {
  const expressions = new Set(config.expression_nodes?.map(n => n.id));
  const { station, model } = expressionSource(config, sourceId);
  if (!station || !model || !expressionChoices.some(c => c.id === sourceId) || routes.some(route => !expressions.has(route))
      || !expressionAvailable(config, sourceId, routes)) {
    throw new Error('所选线路尚未就绪或不适用于这些最终表达节点');
  }
  const overrides = { ...config.overrides };
  for (const route of routes) {
    overrides[route] = [sourceId];
  }
  return {
    ...config,
    overrides,
    expression_nodes: config.expression_nodes?.map(node => routes.includes(node.id)
      ? { ...node, source_id: sourceId, source_name: station.name, model: model.model }
      : node),
    stations: config.stations.map(station => ({ ...station, models: station.models.map(model => {
      if (model.id !== sourceId) return model;
      const roles = model.roles?.length ? model.roles : model.id === 'direct_pro' ? ['main'] : ['internal'];
      return { ...model, roles: [...new Set([...roles, 'expression'])] };
    }) })),
  };
}
