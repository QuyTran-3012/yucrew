export interface IntegrationAdapter {
  readonly name: string;
  connect(): Promise<boolean>;
}

export class Adapter implements IntegrationAdapter {
  readonly name = "{{integration}}";

  async connect(): Promise<boolean> {
    return true;
  }
}
