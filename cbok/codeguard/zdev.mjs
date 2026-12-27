// The MR tools omit diff_refs and pagination. Reuse zdev's read-only client methods.
import fs from 'node:fs';
import net from 'node:net';

const { config, service, path, client_url } = JSON.parse(fs.readFileSync(0, 'utf8'));
const { AtlassianHttpClient, GitLabHttpClient, setupDnsOverride } = await import(client_url);
try {
  let client;
  if (service === 'jira') {
    client = new AtlassianHttpClient(config.JIRA_URL, '/rest/api/2', config.JIRA_USER, config.JIRA_TOKEN);
  } else {
    // Same GitLab host mapping as scripts/gitlab-api.sh.
    const url = config.GITLAB_URL === 'http://dev.zstack.io:9080' ? 'http://gitlab.zstack.io' : config.GITLAB_URL;
    if (config.GITLAB_RESOLVE_IP) {
      net.setDefaultAutoSelectFamily?.(false);
      setupDnsOverride(new URL(url).hostname, config.GITLAB_RESOLVE_IP);
    }
    client = new GitLabHttpClient(url + '/api/v4', config.GITLAB_TOKEN);
  }
  const value = await client.get(path);
  if (typeof value !== 'object' || value === null) throw new Error();
  process.stdout.write(JSON.stringify({value}));
} catch (err) {
  const reason = err.statusCode ? 'HTTP ' + err.statusCode : err.cause?.code || '请求失败或返回非 JSON 数据';
  process.stdout.write(JSON.stringify({error: reason}));
}
