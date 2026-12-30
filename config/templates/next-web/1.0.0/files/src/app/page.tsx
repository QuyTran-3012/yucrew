import { WelcomeFeature } from "@/features/welcome/welcome-feature";

const projectName = "{{project_name}}";
const projectDescription = "{{description}}";

export default function Page() {
  return (
    <main>
      <header>
        <h1>{projectName}</h1>
        <p>{projectDescription}</p>
      </header>
      <WelcomeFeature />
    </main>
  );
}
